"""The Tackle Box - dynamic player knowledge.

Builds a fast FEN-keyed lookup of everything we know about one player from

* the Lichess public API  (``https://lichess.org/api/games/user/<username>``), or
* a local PGN file (for example a collection of Bobby Fischer's games),

and distils their stylistic tendencies (aggression, trade frequency, ...).

Index layout
------------
``book[epd] -> PositionEntry`` where ``epd`` is ``board.epd()`` (placement, side
to move, castling rights, en-passant square). Only moves *played by the profiled
player* are stored, so the entry for a position answers "what does this player
usually do here, and how did it work out for them?".
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.pgn

from config import CACHE_DIR, DATA_DIR

LICHESS_URL = "https://lichess.org/api/games/user/{user}"
PIECE_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}


class TackleBoxError(RuntimeError):
    """Raised when games cannot be fetched or parsed; the message says what to do."""


# --------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------
@dataclass(slots=True)
class MoveStat:
    count: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0

    @property
    def win_rate(self) -> float:
        return (self.wins + 0.5 * self.draws) / self.count if self.count else 0.0


@dataclass(slots=True)
class PositionEntry:
    total: int = 0
    moves: dict[str, MoveStat] = field(default_factory=dict)


@dataclass(slots=True)
class BookMove:
    move: chess.Move
    san: str
    count: int
    share: float
    win_rate: float


@dataclass(slots=True)
class StyleProfile:
    games: int = 0
    moves: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    aggression: float = 0.0       # 0-100, relative scale (see _aggression_score)
    trade_frequency: float = 0.0  # share of the player's moves that start an even trade
    queen_trades_per_game: float = 0.0
    check_rate: float = 0.0
    capture_rate: float = 0.0
    avg_game_length: float = 0.0  # in full moves
    kingside_castle_rate: float = 0.0
    first_moves_white: list[tuple[str, int]] = field(default_factory=list)

    @property
    def score_rate(self) -> float:
        n = self.wins + self.draws + self.losses
        return (self.wins + 0.5 * self.draws) / n if n else 0.0

    def tagline(self) -> str:
        if not self.games:
            return "no games loaded"
        mood = "ferocious attacker" if self.aggression >= 70 else "aggressive" if self.aggression >= 45 else "positional"
        trades = "avoids trades" if self.trade_frequency < 0.05 else "trades readily" if self.trade_frequency > 0.10 else "average trader"
        return f"{mood}, {trades}"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _norm_tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]


def name_matches(header: str, player: str, fuzzy: bool) -> bool:
    """Does PGN header `header` refer to `player`?

    Lichess usernames match exactly (case-insensitive). PGN names are fuzzy:
    "Bobby Fischer" matches "Fischer, Robert James" through the surname.
    """
    h, p = _norm_tokens(header), _norm_tokens(player)
    if not h or not p:
        return False
    if h == p or "".join(h) == "".join(p):
        return True
    if not fuzzy:
        return False
    if set(p) <= set(h):
        return True
    surname = max(p, key=len)
    return len(surname) >= 4 and surname in h


def _result_for(result: str, color: chess.Color) -> str | None:
    if result == "1/2-1/2":
        return "d"
    if result == "1-0":
        return "w" if color == chess.WHITE else "l"
    if result == "0-1":
        return "w" if color == chess.BLACK else "l"
    return None


def epd_key(board: chess.Board) -> str:
    return board.epd()


# --------------------------------------------------------------------------
# The Tackle Box
# --------------------------------------------------------------------------
class TackleBox:
    def __init__(self, player: str | None = None, max_book_ply: int = 60, fuzzy: bool = True, source: str = "empty") -> None:
        self.player = player
        self.max_book_ply = max_book_ply
        self.fuzzy = fuzzy
        self.source = source
        self.book: dict[str, PositionEntry] = {}
        self.style = StyleProfile()
        self._acc: Counter[str] = Counter()
        self._first_moves: Counter[str] = Counter()
        self._game_plies = 0

    # ------------------------------------------------------------ constructors
    @classmethod
    def from_pgn_text(cls, text: str, player: str | None, source: str = "pgn", fuzzy: bool = True, **kw) -> "TackleBox":
        box = cls(player, fuzzy=fuzzy, source=source, **kw)
        stream = io.StringIO(text)
        while True:
            game = chess.pgn.read_game(stream)  # illegal moves end up in game.errors, never raise
            if game is None:
                break
            box.add_game(game)
        box._finalize()
        return box

    @classmethod
    def from_pgn(cls, path: str | Path, player: str | None = None, **kw) -> "TackleBox":
        p = Path(path).expanduser()
        if not p.exists():
            raise TackleBoxError(f"PGN file not found: {p}")
        text = p.read_text(encoding="utf-8", errors="replace")
        return cls.from_pgn_text(text, player, source=f"pgn:{p.name}", fuzzy=True, **kw)

    @classmethod
    def from_lichess(
        cls,
        username: str,
        max_games: int = 200,
        token: str | None = None,
        perf_type: str | None = None,
        timeout: float = 30.0,
        cache_dir: Path = CACHE_DIR,
        **kw,
    ) -> "TackleBox":
        """Download recent games from Lichess (cached on disk; the cache is the offline fallback)."""
        token = token or os.environ.get("LICHESS_TOKEN")
        cache = Path(cache_dir) / f"lichess_{re.sub(r'[^A-Za-z0-9_-]', '_', username.lower())}.pgn"
        params = {"max": str(max_games), "moves": "true", "tags": "true", "opening": "true", "finished": "true"}
        if perf_type:
            params["perfType"] = perf_type
        url = LICHESS_URL.format(user=urllib.parse.quote(username)) + "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/x-chess-pgn", "User-Agent": "TheFischerMan/1.0 (opponent preparation tool)"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
            origin = f"lichess:{username}"
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise TackleBoxError(f"Lichess user '{username}' does not exist (HTTP 404).") from exc
            if exc.code == 429:
                raise TackleBoxError("Lichess rate limit hit (HTTP 429): wait a minute, or set LICHESS_TOKEN.") from exc
            if not cache.exists():
                raise TackleBoxError(f"Lichess returned HTTP {exc.code} and there is no cached copy.") from exc
            text, origin = cache.read_text(encoding="utf-8"), f"lichess-cache:{username}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if not cache.exists():
                raise TackleBoxError(
                    f"Could not reach Lichess ({exc}). Check your connection, or use --pgn FILE with a local PGN."
                ) from exc
            text, origin = cache.read_text(encoding="utf-8"), f"lichess-cache:{username}"
        if not text.strip():
            raise TackleBoxError(f"Lichess returned no games for '{username}'.")
        return cls.from_pgn_text(text, username, source=origin, fuzzy=False, **kw)

    # --------------------------------------------------------------- indexing
    def _player_color(self, game: chess.pgn.Game) -> chess.Color | None:
        if not self.player:
            return None
        white, black = game.headers.get("White", ""), game.headers.get("Black", "")
        if name_matches(white, self.player, self.fuzzy):
            return chess.WHITE
        if name_matches(black, self.player, self.fuzzy):
            return chess.BLACK
        return None

    def add_game(self, game: chess.pgn.Game) -> bool:
        """Index one game. Returns False if the profiled player did not play in it."""
        color = self._player_color(game)
        if self.player and color is None:
            return False
        colors = (color,) if color is not None else (chess.WHITE, chess.BLACK)
        result = game.headers.get("Result", "*")
        board = game.board()
        a = self._acc
        plies = 0
        a["games"] += 1
        if color is not None:
            outcome = _result_for(result, color)
            if outcome:
                a[{"w": "wins", "d": "draws", "l": "losses"}[outcome]] += 1

        for node in game.mainline():
            move = node.move
            mover = board.turn
            if mover in colors:
                plies += 1
                self._observe(board, move, mover, result, plies)
            board.push(move)
        self._game_plies += board.fullmove_number
        return True

    def _observe(self, board: chess.Board, move: chess.Move, mover: chess.Color, result: str, ply_no: int) -> None:
        a = self._acc
        a["moves"] += 1
        piece = board.piece_at(move.from_square)
        pt = piece.piece_type if piece else chess.PAWN
        is_cap = board.is_capture(move)
        victim = board.piece_at(move.to_square)
        victim_value = PIECE_VALUE[victim.piece_type] if victim else (1 if is_cap else 0)
        gives_check = board.gives_check(move)

        # ---- book entry (opening/middlegame only, keeps the dict small) -------
        if board.ply() < self.max_book_ply:
            entry = self.book.setdefault(epd_key(board), PositionEntry())
            stat = entry.moves.setdefault(move.uci(), MoveStat())
            outcome = _result_for(result, mover)
            entry.total += 1
            stat.count += 1
            if outcome == "w":
                stat.wins += 1
            elif outcome == "d":
                stat.draws += 1
            elif outcome == "l":
                stat.losses += 1
        if board.fullmove_number == 1 and mover == chess.WHITE:
            self._first_moves[board.san(move)] += 1

        # ---- style statistics ---------------------------------------------------
        if gives_check:
            a["checks"] += 1
        if is_cap:
            a["captures"] += 1
        if board.is_castling(move):
            if board.is_kingside_castling(move):
                a["castle_k"] += 1
            a["castles"] += 1
        if pt == chess.PAWN:
            rank = chess.square_rank(move.to_square) if mover == chess.WHITE else 7 - chess.square_rank(move.to_square)
            enemy_king = board.king(not mover)
            if rank >= 4 and enemy_king is not None and abs(chess.square_file(move.to_square) - chess.square_file(enemy_king)) <= 2:
                a["storms"] += 1

        mover_value = PIECE_VALUE[pt]
        opp = not mover
        board.push(move)
        try:
            if is_cap and victim_value >= 3 and board.is_attacked_by(opp, move.to_square) and abs(mover_value - victim_value) <= 1:
                a["trades"] += 1
                if pt == chess.QUEEN and victim and victim.piece_type == chess.QUEEN:
                    a["queen_trades"] += 1
            # a sacrifice: we put more value on an attacked square than we took
            if pt not in (chess.PAWN, chess.KING) and board.is_attacked_by(opp, move.to_square):
                cheapest = min((PIECE_VALUE[board.piece_type_at(s)] for s in board.attackers(opp, move.to_square)), default=99)
                if mover_value - victim_value >= 2 and (cheapest < mover_value or not board.is_attacked_by(mover, move.to_square)):
                    a["sacrifices"] += 1
        finally:
            board.pop()

    def _finalize(self) -> None:
        a, s = self._acc, self.style
        s.games, s.moves = a["games"], a["moves"]
        s.wins, s.draws, s.losses = a["wins"], a["draws"], a["losses"]
        m = max(1, s.moves)
        s.check_rate = a["checks"] / m
        s.capture_rate = a["captures"] / m
        s.trade_frequency = a["trades"] / m
        s.queen_trades_per_game = a["queen_trades"] / max(1, s.games)
        s.avg_game_length = self._game_plies / max(1, s.games)
        s.kingside_castle_rate = a["castle_k"] / a["castles"] if a["castles"] else 0.0
        s.first_moves_white = self._first_moves.most_common(3)
        raw = 2.0 * s.check_rate + s.capture_rate + 1.5 * (a["storms"] / m) + 4.0 * (a["sacrifices"] / m)
        s.aggression = max(0.0, min(100.0, 100.0 * raw / 0.6))

    # ---------------------------------------------------------------- queries
    @property
    def positions(self) -> int:
        return len(self.book)

    def lookup(self, board: chess.Board, limit: int = 5) -> list[BookMove]:
        """Moves the profiled player has played from exactly this position, most frequent first."""
        entry = self.book.get(epd_key(board))
        if not entry:
            return []
        out: list[BookMove] = []
        for uci, stat in sorted(entry.moves.items(), key=lambda kv: -kv[1].count):
            try:
                move = chess.Move.from_uci(uci)
                if move not in board.legal_moves:
                    continue
                out.append(BookMove(move, board.san(move), stat.count, stat.count / entry.total, stat.win_rate))
            except ValueError:
                continue
            if len(out) >= limit:
                break
        return out

    def reply_prior(self, board_after_our_move: chess.Board) -> tuple[dict[chess.Move, float], int]:
        """(move -> probability, sample size) for the profiled player's reply."""
        entry = self.book.get(epd_key(board_after_our_move))
        if not entry:
            return {}, 0
        probs: dict[chess.Move, float] = {}
        for uci, stat in entry.moves.items():
            try:
                move = chess.Move.from_uci(uci)
            except ValueError:
                continue
            if move in board_after_our_move.legal_moves:
                probs[move] = stat.count / entry.total
        return probs, entry.total

    def summary(self) -> dict[str, object]:
        s = self.style
        return {
            "player": self.player,
            "source": self.source,
            "games": s.games,
            "positions": self.positions,
            "aggression": round(s.aggression, 1),
            "trade_frequency": round(s.trade_frequency, 3),
            "queen_trades_per_game": round(s.queen_trades_per_game, 2),
            "check_rate": round(s.check_rate, 3),
            "capture_rate": round(s.capture_rate, 3),
            "score_rate": round(s.score_rate, 3),
            "tagline": s.tagline(),
        }

    def to_json(self) -> str:
        return json.dumps(self.summary(), indent=2)


# --------------------------------------------------------------------------
# Resolution: "a player name or Lichess username" -> TackleBox
# --------------------------------------------------------------------------
def resolve_tackle_box(
    player: str | None,
    pgn: str | None = None,
    source: str = "auto",
    max_games: int = 200,
    perf_type: str | None = None,
) -> TackleBox:
    """Build a TackleBox from whatever the user gave us.

    * ``pgn`` given                      -> that file, filtered by ``player`` (if any)
    * ``source='pgn'`` / auto + local    -> ``data/<player>.pgn`` or any ``data/*<surname>*.pgn``
    * otherwise                          -> Lichess username

    Raises TackleBoxError with a human-readable message when nothing works.
    """
    if pgn:
        return TackleBox.from_pgn(pgn, player)
    if not player:
        raise TackleBoxError("Give --player NAME_OR_LICHESS_USERNAME, or --pgn FILE.")

    if source in ("auto", "pgn"):
        tokens = _norm_tokens(player)
        slug = "_".join(tokens)
        candidates = [DATA_DIR / f"{slug}.pgn"]
        if tokens:
            surname = max(tokens, key=len)
            candidates += sorted(p for p in DATA_DIR.glob("*.pgn") if surname in p.stem.lower())
        for path in candidates:
            if path.exists():
                return TackleBox.from_pgn(path, player)
        if source == "pgn":
            raise TackleBoxError(f"No local PGN for '{player}' in {DATA_DIR}. Pass --pgn FILE.")

    return TackleBox.from_lichess(player, max_games=max_games, perf_type=perf_type)
