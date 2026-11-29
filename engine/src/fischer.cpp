/*
  The Fischer Man - an adaptive, opponent-profiling fork of Stockfish.
  Copyright (C) 2026 The Fischer Man contributors

  Based on Stockfish, Copyright (C) 2004-2026 The Stockfish developers (see AUTHORS file)

  This program is free software: you can redistribute it and/or modify
  it under the terms of the GNU General Public License as published by
  the Free Software Foundation, either version 3 of the License, or
  (at your option) any later version.

  This program is distributed in the hope that it will be useful,
  but WITHOUT ANY WARRANTY; without even the implied warranty of
  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
  GNU General Public License for more details.

  You should have received a copy of the GNU General Public License
  along with this program.  If not, see <http://www.gnu.org/licenses/>.
*/

#include "fischer.h"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cstdlib>

#include "bitboard.h"
#include "position.h"
#include "types.h"

namespace Stockfish::Fischer {

namespace {

// Defaults mirror the UCI option defaults registered by the patcher.
std::atomic<int> g_aggression{35};
std::atomic<int> g_contempt{20};
std::atomic<int> g_mode{int(Mode::GM)};
std::atomic<int> g_rootColor{int(WHITE)};

constexpr auto relaxed = std::memory_order_relaxed;

// All bonuses below are expressed in milli-pawns and converted with this.
inline int milli_to_value(int milli) { return milli * int(PawnValue) / 1000; }

std::string upper(std::string s) {
    for (char& c : s)
        c = char(std::toupper(static_cast<unsigned char>(c)));
    return s;
}

// Weight (milli-pawns per attacked king-zone square) of each attacking piece.
constexpr int AttackWeight[PIECE_TYPE_NB] = {0, 0, 22, 20, 30, 45, 0, 0};

// Pressure `us` puts on the enemy king: pieces hitting the king zone, scaled
// up when several pieces join the attack, plus a bonus for advanced pawns on
// the files around the enemy king (the classic pawn storm).
int king_pressure(const Position& pos, Color us) {

    const Color    them = ~us;
    const Square   eksq = pos.square<KING>(them);
    const Bitboard zone = attacks_bb<KING>(eksq) | eksq;
    const Bitboard occ  = pos.pieces();

    int attackers = 0, weight = 0;

    for (PieceType pt : {KNIGHT, BISHOP, ROOK, QUEEN})
    {
        Bitboard b = pos.pieces(us, pt);
        while (b)
        {
            const Square s = pop_lsb(b);
            const int    n = popcount(attacks_bb(pt, s, occ) & zone);
            if (n)
            {
                ++attackers;
                weight += n * AttackWeight[pt];
            }
        }
    }

    weight = weight * (2 + attackers) / 3;

    Bitboard pawns = pos.pieces(us, PAWN);
    while (pawns)
    {
        const Square s = pop_lsb(pawns);
        const int    r = int(relative_rank(us, s)) - int(RANK_4);
        if (r > 0 && distance<File>(s, eksq) <= 2)
            weight += 12 * r;
    }

    return weight;
}

}  // namespace


// ---- UCI option plumbing ---------------------------------------------------

void set_aggression(int v) { g_aggression.store(std::clamp(v, 0, 100), relaxed); }
void set_contempt(int v) { g_contempt.store(std::clamp(v, 0, 100), relaxed); }

void set_mode(const std::string& name) {
    const std::string m = upper(name);
    if (m == "BOT")
        g_mode.store(int(Mode::BOT), relaxed);
    else if (m == "NOOB")
        g_mode.store(int(Mode::NOOB), relaxed);
    else  // "GM", "HUMAN" and anything unknown fall back to the human style
        g_mode.store(int(Mode::GM), relaxed);
}

int  aggression() { return g_aggression.load(relaxed); }
int  contempt() { return g_contempt.load(relaxed); }
Mode mode() { return Mode(g_mode.load(relaxed)); }

std::string mode_name() {
    switch (mode())
    {
    case Mode::BOT :
        return "BOT";
    case Mode::NOOB :
        return "NOOB";
    default :
        return "GM";
    }
}

bool active() { return mode() != Mode::BOT && (aggression() > 0 || contempt() > 0); }


// ---- Search hooks ----------------------------------------------------------

void set_root(const Position& rootPos) {
    g_rootColor.store(int(rootPos.side_to_move()), relaxed);
}

Color root_color() { return Color(g_rootColor.load(relaxed)); }


int eval_adjust(const Position& pos, int v) {

    if (!active())
        return v;

    const Mode  m    = mode();
    const int   agg  = m == Mode::NOOB ? std::min(100, aggression() * 5 / 4) : aggression();
    const int   con  = contempt();
    const Color root = root_color();
    const int   sgn  = pos.side_to_move() == root ? 1 : -1;
    const int   vRoot = sgn * v;  // evaluation from the point of view of "us"

    // How much of the starting material is still on the board (0..1000)
    const int keep = std::min(1000, int(pos.non_pawn_material()) * 1000 / 16000);

    int bonus = 0;  // milli-pawns, from the root player's point of view

    // 1. Dynamism: reward our king attack, discount the enemy's counterplay.
    if (agg > 0)
    {
        const int net = king_pressure(pos, root) - king_pressure(pos, ~root) / 2;
        bonus += std::clamp(net, -400, 400) * agg / 100;
    }

    // 2. Keep the pieces (and the queens) on while we are not worse: sharp
    //    positions need material, and weak opponents blunder it away.
    if (agg > 0 && vRoot > -int(PawnValue) / 2)
    {
        bonus += keep * agg / 1000;
        if (pos.count<QUEEN>(WHITE) && pos.count<QUEEN>(BLACK))
            bonus += (m == Mode::NOOB ? 70 : 35) * agg / 100;
    }

    // 3. Anti-human contempt: a draw is a failure against a human, so
    //    nudge near-equal positions in our favour. The nudge fades out as
    //    the evaluation becomes decisive, and shrinks in sparse endgames.
    if (con > 0)
    {
        const int absMilli = std::abs(vRoot) * 1000 / int(PawnValue);
        const int fade     = std::max(0, 1500 - absMilli);              // 0..1500
        const int scale    = 400 + 600 * keep / 1000;                   // 400..1000
        bonus += con * 10 * fade / 1500 * scale / 1000;
    }

    return v + sgn * milli_to_value(bonus);
}


bool is_sharp(const Position& pos, Move m) {

    const Color  us   = pos.side_to_move();
    const Square eksq = pos.square<KING>(~us);
    const Square from = m.from_sq();
    const Square to   = m.to_sq();

    if (m.type_of() == CASTLING)
        return false;

    if (pos.gives_check(m))
        return true;

    const PieceType pt = type_of(pos.moved_piece(m));

    if (pt == KING)
        return false;

    // Pawn storm: a pawn crossing into the enemy half near the enemy king
    if (pt == PAWN)
        return relative_rank(us, to) >= RANK_5 && distance<File>(to, eksq) <= 2;

    // A piece jumping into the enemy king's neighbourhood
    if (distance(to, eksq) <= 2 && distance(from, eksq) > distance(to, eksq))
        return true;

    // A capture that gives up material on paper: the piece sacrifice
    if (pos.capture(m))
    {
        const Value gain = PieceValue[pos.piece_on(to)];
        const Value risk = PieceValue[pos.moved_piece(m)];
        return risk > gain + PawnValue / 2 && (pos.attackers_to(to) & pos.pieces(~us));
    }

    return false;
}


int ordering_bonus(const Position& pos, Move m) {

    if (!active() || pos.side_to_move() != root_color())
        return 0;

    return is_sharp(pos, m) ? aggression() * 140 : 0;
}


int reduction_relief(int unit) { return unit * aggression() / 150; }

}  // namespace Stockfish::Fischer
