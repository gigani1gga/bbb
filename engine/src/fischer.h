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

#ifndef FISCHER_H_INCLUDED
#define FISCHER_H_INCLUDED

#include <string>

#include "types.h"

namespace Stockfish {

class Position;

// The Fischer module biases Stockfish towards sharp, dynamic, attacking chess
// when the opponent is a human, and switches itself off completely when the
// opponent is a bot. It is driven by three UCI options:
//
//   FischerAggression  spin   0..100   strength of the attacking bias
//   AntiHumanContempt  spin   0..100   draw/simplification aversion (centipawns)
//   OpponentMode       combo  GM | BOT | NOOB
//
// All state is held in relaxed atomics, so reading it from search threads is
// cheap and race free.
namespace Fischer {

enum class Mode : int {
    GM   = 0,  // strong human: sharp but sound, keep the balance of risk
    BOT  = 1,  // engine opponent: pure Stockfish, every hook is a no-op
    NOOB = 2   // weak human: keep queens on, press the attack
};

// ---- UCI option plumbing -------------------------------------------------
void set_aggression(int v);
void set_contempt(int v);
void set_mode(const std::string& name);

int         aggression();
int         contempt();
Mode        mode();
std::string mode_name();

// True when at least one hook is allowed to change Stockfish's behaviour.
bool active();

// ---- Search hooks ---------------------------------------------------------
// Remember which colour is "us" for the current search (side to move at root).
void  set_root(const Position& rootPos);
Color root_color();

// Adjusts a static evaluation (internal units, side-to-move point of view).
// Called from Eval::evaluate() just before the tablebase clamp.
int eval_adjust(const Position& pos, int v);

// True for moves that Bobby Fischer would have found attractive: checks,
// pieces landing next to the enemy king, pawn storms and sound sacrifices.
// Must be called BEFORE the move is made.
bool is_sharp(const Position& pos, Move m);

// Extra move-ordering score for quiet moves (added in MovePicker::score()).
int ordering_bonus(const Position& pos, Move m);

// Late-move-reduction relief for sharp moves, expressed in `unit` per ply
// (1024 for Stockfish >= 17, 1 for older versions that count whole plies).
int reduction_relief(int unit);

}  // namespace Fischer
}  // namespace Stockfish

#endif  // #ifndef FISCHER_H_INCLUDED
