#!/usr/bin/env python3
"""The Fischer Man - adaptive, opponent-profiling chess engine (Rich CLI).

Examples
--------
  python main.py --doctor                          # check engine / libraries
  python main.py --player fischer --sim gm         # self-contained demo vs a simulated GM
  python main.py --player DrNykterstein --color black
  python main.py --pgn data/fischer_sample.pgn --player "Bobby Fischer" --sim noob
  python main.py --vs-stockfish --opp-elo 1800 --color black   # Fischer Man vs Stockfish
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

try:
    import chess
    import chess.pgn
    from rich.console import Console
    from rich.live import Live
    from rich.panel import Panel
    from rich.prompt import Prompt
except ImportError as exc:  # pragma: no cover - friendly message instead of a traceback
    sys.exit(f"Missing dependency ({exc.name}). Run:  pip install -r requirements.txt")

from bait_selector import BaitSelector, clip
from config import DATA_DIR, Settings
from dashboard import UIState, render
from engine_wrapper import Engine, EngineNotFound, discover_engine
from hook_profiler import HookProfiler, Profile
from human_model import load_human_model
from sim_opponent import SimOpponent, StockfishOpponent
from tackle_box import TackleBox, TackleBoxError, resolve_tackle_box

FORCE_NAMES = {"noob": Profile.NOOB, "human": Profile.HUMAN, "gm": Profile.HUMAN, "bot": Profile.BOT}


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="The Fischer Man", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("-p", "--player", help="opponent's name or Lichess username (Tackle Box source)")
    ap.add_argument("--pgn", help="local PGN file with the opponent's games")
    ap.add_argument("--source", choices=["auto", "lichess", "pgn"], default="auto")
    ap.add_argument("--max-games", type=int, default=200, help="Lichess games to download")
    ap.add_argument("--perf", help="Lichess perfType filter (blitz, rapid, classical, ...)")
    ap.add_argument("--color", choices=["white", "black"], default="white", help="the colour WE play")
    ap.add_argument("--fen", help="start from this FEN")
    ap.add_argument("--engine", help="engine binary, or a stockfish.js file (run with node)")
    ap.add_argument("--maia", help="Maia ONNX weights (default: first models/maia*.onnx)")
    ap.add_argument("--think", type=float, default=1.0, help="scale all engine time budgets")
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--hash", type=int, default=64, help="hash table MB")
    ap.add_argument("--aggression", type=int, default=35, help="FischerAggression 0-100 (fork only)")
    ap.add_argument("--contempt", type=int, default=20, help="AntiHumanContempt 0-100 (fork only)")
    ap.add_argument("--sim", choices=["noob", "gm", "bot"], help="simulate the opponent instead of typing its moves")
    ap.add_argument("--vs-stockfish", action="store_true", help="MOD: play against a real Stockfish instead of typing moves")
    ap.add_argument("--opp-elo", type=int, default=1500, help="Stockfish opponent strength (1320-3190, 0 = full)")
    ap.add_argument("--opp-engine", help="engine binary for the Stockfish opponent (default: system stockfish / bundled WASM)")
    ap.add_argument("--opp-time", type=float, default=0.3, help="seconds per Stockfish move")
    ap.add_argument("--human-clock", action="store_true", help="give the Stockfish opponent a human-looking clock")
    ap.add_argument("--max-plies", type=int, default=160, help="stop a --sim game after this many plies")
    ap.add_argument("--seed", type=int, help="random seed for --sim")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds to pause between --sim moves")
    ap.add_argument("--doctor", action="store_true", help="check the setup and exit")
    return ap.parse_args(argv)


# ---------------------------------------------------------------------------
def doctor(args: argparse.Namespace, console: Console) -> int:
    console.print("[bold]The Fischer Man - setup check[/bold]")
    ok = True
    console.print(f"  python-chess {chess.__version__}  [green]ok[/green]")
    try:
        spec = discover_engine(args.engine)
        with Engine(spec).start() as eng:
            native = eng.fischer_native
            console.print(f"  engine: {eng.name} via {spec.kind} [green]ok[/green]")
            console.print(
                "  Fischer options: " + ("[green]present (OpponentMode, FischerAggression, AntiHumanContempt)[/green]"
                                          if native else "[yellow]absent - plain engine; run `make engine` for the real fork[/yellow]")
            )
    except EngineNotFound as exc:
        console.print(f"  engine: [red]{exc}[/red]")
        ok = False
    _, status = load_human_model(args.maia)
    console.print(f"  human model: {status}")
    pgns = sorted(p.name for p in DATA_DIR.glob("*.pgn"))
    console.print(f"  local PGNs in data/: {', '.join(pgns) or 'none'}")
    return 0 if ok else 2


def load_box(args: argparse.Namespace, console: Console) -> TackleBox:
    if not args.player and not args.pgn:
        return TackleBox(None, source="none")
    try:
        box = resolve_tackle_box(args.player, args.pgn, args.source, args.max_games, args.perf)
        console.print(f"[blue]Tackle Box:[/blue] {box.style.games} games, {box.positions} positions from {box.source}")
        return box
    except TackleBoxError as exc:
        console.print(Panel(str(exc), title="Tackle Box unavailable - continuing without it", border_style="yellow"))
        return TackleBox(args.player, source="unavailable")


def save_game(board: chess.Board, args: argparse.Namespace, path: Path) -> None:
    game = chess.pgn.Game.from_board(board)
    us, them = "The Fischer Man", args.player or "Opponent"
    game.headers["White"], game.headers["Black"] = (us, them) if args.color == "white" else (them, us)
    game.headers["Result"] = board.result(claim_draw=True)
    path.write_text(str(game) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
def play(args: argparse.Namespace, console: Console) -> int:
    settings = Settings(threads=args.threads, hash_mb=args.hash)
    budget = settings.budget.scaled(args.think)
    box = load_box(args, console)

    try:
        spec = discover_engine(args.engine)
        engine = Engine(spec, settings.threads, settings.hash_mb).start()
    except EngineNotFound as exc:
        console.print(Panel(str(exc), title="Engine not available", border_style="red"))
        return 2

    human, human_status = load_human_model(args.maia, settings.bait.book_min_hits, settings.bait.book_max_weight)
    selector = BaitSelector(engine, human, box, settings.bait, budget, args.aggression, args.contempt)
    hook = HookProfiler(settings.hook)
    sim = None
    opp_engine: Engine | None = None
    if args.vs_stockfish:
        try:
            opp_spec = discover_engine(args.opp_engine) if args.opp_engine else discover_engine(None)
            opp_engine = Engine(opp_spec, 1, settings.hash_mb).start()
        except EngineNotFound as exc:
            console.print(Panel(str(exc), title="Stockfish opponent not available", border_style="red"))
            engine.close()
            return 2
        sim = StockfishOpponent(opp_engine, args.opp_elo or None, args.opp_time, args.human_clock, args.seed)
        args.sim = f"stockfish {args.opp_elo or 'full'}"
    elif args.sim:
        sim = SimOpponent(engine, {"noob": Profile.NOOB, "gm": Profile.HUMAN, "bot": Profile.BOT}[args.sim], budget.sim, args.seed)

    board = chess.Board(args.fen) if args.fen else chess.Board()
    our = chess.WHITE if args.color == "white" else chess.BLACK
    state = UIState(
        board=board, our_color=our, engine_label=engine.name, human_label=human_status,
        native=engine.fischer_native, tackle=box, sim=args.sim,
    )

    expected_cp: float | None = None
    expected_reply: chess.Move | None = None
    opp_move: chess.Move | None = None
    opp_seconds: float | None = None
    turn_started = time.monotonic()
    live: Live | None = Live(console=console, auto_refresh=False) if sim else None

    def show() -> None:
        r = render(state, console.width)
        if live is not None:
            live.update(r, refresh=True)
        else:
            console.clear()
            console.print(r)

    try:
        if live is not None:
            live.start()
        while not board.is_game_over(claim_draw=True) and len(state.sans) < args.max_plies:
            if board.turn == our:
                state.status = "Thinking..."
                show()
                root = selector.analyse_root(board)
                if root is None:
                    break
                if opp_move is not None and expected_cp is not None:
                    loss = max(0.0, clip(root.cp) - clip(expected_cp))
                    hook.record(loss, opp_seconds, opp_move == expected_reply, ply=len(state.sans))
                    state.hook = hook.classification
                    state.loss_window = [s.cp_loss for s in hook.window]
                profile = state.forced or state.hook.profile
                decision = selector.choose(board, root, profile, state.hook.confidence, state.hook.acpl)
                state.decision = decision
                state.sans.append(board.san(decision.move))
                board.push(decision.move)
                state.last_move = decision.move
                expected_cp, expected_reply = decision.expected_cp, decision.expected_reply
                state.status = f"We played {decision.san}."
                turn_started = time.monotonic()
                show()
                if sim and args.pause:
                    time.sleep(args.pause)
            else:
                if sim is not None:
                    move, opp_seconds = sim.move(board)
                else:
                    state.status = "Your move (opponent's move in SAN/UCI, or /help)."
                    show()
                    move = None
                    while move is None:
                        text = Prompt.ask("opponent's move").strip()
                        if text.startswith("/"):
                            result = handle_command(text, state, console)
                            if result == "quit":
                                raise KeyboardInterrupt
                            continue
                        move = parse_move(board, text)
                        if move is None:
                            console.print("[red]Illegal or unreadable move - try again (e.g. e4, Nf3, e2e4).[/red]")
                    opp_seconds = time.monotonic() - turn_started
                opp_move = move
                state.sans.append(board.san(move))
                board.push(move)
                state.last_move = move
                state.status = f"Opponent played {state.sans[-1]} in {opp_seconds:.1f}s."
    except KeyboardInterrupt:
        state.status = "Interrupted."
    finally:
        if live is not None:
            live.stop()
        engine.close()
        if opp_engine is not None:
            opp_engine.close()

    show_final(console, board, state, args)
    return 0


def parse_move(board: chess.Board, text: str) -> chess.Move | None:
    for parser in (board.parse_san, board.parse_uci):
        try:
            return parser(text)
        except ValueError:
            continue
    return None


def handle_command(text: str, state: UIState, console: Console) -> str | None:
    cmd, *rest = text[1:].split()
    if cmd in ("q", "quit", "exit"):
        return "quit"
    if cmd == "force" and rest:
        choice = rest[0].lower()
        if choice == "auto":
            state.forced = None
            console.print("Profile: automatic.")
        elif choice in FORCE_NAMES:
            state.forced = FORCE_NAMES[choice]
            console.print(f"Profile forced to {state.forced.label}.")
        else:
            console.print("Usage: /force noob|gm|bot|auto")
    elif cmd == "fen":
        console.print(state.board.fen())
    else:
        console.print("Commands: /force noob|gm|bot|auto   /fen   /quit")
    return None


def show_final(console: Console, board: chess.Board, state: UIState, args: argparse.Namespace) -> None:
    console.print(render(state, console.width))
    outcome = board.outcome(claim_draw=True)
    if outcome:
        console.print(f"[bold]Game over:[/bold] {board.result(claim_draw=True)} ({outcome.termination.name.lower()})")
    h = state.hook
    console.print(f"[bold]Final read on opponent:[/bold] {h.profile.label} ({h.confidence:.0%})  ACPL {h.acpl if h.acpl is not None else '-'}")
    if state.sans:
        path = DATA_DIR / "last_game.pgn"
        try:
            save_game(board, args, path)
            console.print(f"Game saved to {path}")
        except OSError as exc:
            console.print(f"[yellow]Could not save PGN: {exc}[/yellow]")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    console = Console()
    if args.doctor:
        return doctor(args, console)
    return play(args, console)


if __name__ == "__main__":
    sys.exit(main())
