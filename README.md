# The Fischer Man

An adaptive, opponent-profiling fork of Stockfish, named after Bobby Fischer and the art of
baiting and hooking opponents.

* **Hook** (`hook_profiler.py`) - rolling 10-move ACPL + clock-variance profiler. Locks onto NOOB / GM-HUMAN / BOT and flags mid-game engine assistance.
* **Tackle Box** (`tackle_box.py`) - FEN-keyed knowledge of one player from Lichess or a PGN: move frequencies, win rates, aggression and trade tendencies.
* **Bait** (`bait_selector.py`) - picks our move by profile; against humans ranks safe candidates by expected value using a human-likeness model (Maia ONNX or heuristic).
* **Engine fork** (`engine/`) - C++ patches adding `FischerAggression`, `AntiHumanContempt`, `OpponentMode`.
* **Dashboard** (`main.py`, `dashboard.py`) - Rich terminal UI.

## Folder tree

```
the-fischer-man/
├── README.md  LICENSE  Makefile  requirements.txt
├── main.py            CLI + game loop          ├── dashboard.py     Rich panels
├── tackle_box.py      The Tackle Box           ├── hook_profiler.py The Hook
├── bait_selector.py   The Bait                 ├── human_model.py   Maia + heuristic
├── engine_wrapper.py  UCI driver + discovery   ├── sim_opponent.py  --sim opponents
├── config.py          all tunables
├── engine/
│   ├── build.sh  apply_patches.py
│   ├── src/  fischer.h  fischer.cpp  patches/{sf_17.1,sf_18}/*.patch
│   ├── fallback/ stockfish-19-lite.js + .wasm   (plain engine via Node)
│   └── bin/      fischer-man  (after `make engine`)
├── data/  fischer_sample.pgn  cache/    ├── models/  (Maia .onnx)    └── tests/
```

## Setup

```bash
pip install -r requirements.txt     # python-chess, rich (+ numpy/onnxruntime for Maia)
make engine                         # clone Stockfish, patch, build -> engine/bin/fischer-man
python main.py --doctor             # verify everything
python main.py --pgn data/fischer_sample.pgn --player "Bobby Fischer" --sim gm   # demo
```

Engine build needs git, make, a C++17 compiler, python3 and curl/wget (Stockfish downloads its NNUE nets).
`SF_REF=sf_18 make engine`, `ARCH=x86-64-avx2`, `PGO=1` are supported. Windows: use MSYS2 (mingw64) and run `engine/build.sh` there.

**No binary yet?** `main.py` falls back to `stockfish` on PATH, then to the bundled Stockfish.js (needs Node 18+). Everything works with those; only the native sharpness bias is missing, and the dashboard says so.

## Website (GitHub Pages)

`web/` is a static site that runs the Stockfish.js WASM engine in the browser with a JS port of the Hook and Bait on top.
Modes: **The Fischer Man vs Stockfish** (Elo-limited 1320-3190) and **You vs The Fischer Man** (click to move).
Local: `node scripts/build-site.mjs && node scripts/serve.mjs` then open http://localhost:8080.
Deploy: push to `main` with Pages source set to **GitHub Actions** (Settings -> Pages); `.github/workflows/pages.yml` tests (perft + Hook/Bait) and publishes.
A service worker (`coi-serviceworker.js`) supplies the COOP/COEP headers the threaded WASM engine needs; the first visit reloads once.
The browser build runs *plain* Stockfish with a JS sharpness bias; the native fork is the C++ build above.

## Playing

```bash
python main.py --player DrNykterstein --color black      # Lichess username; you type the opponent's moves
python main.py --pgn my_opponent.pgn --player "Surname"  # local PGN
python main.py --sim noob|gm|bot ...                     # simulated opponent, no typing
python main.py --vs-stockfish --opp-elo 1800 --human-clock   # MOD: Fischer Man vs a real Stockfish
```
At the prompt: moves in SAN or UCI, `/force noob|gm|bot|auto`, `/fen`, `/quit`.
Set `LICHESS_TOKEN` to avoid rate limits. Downloaded games are cached in `data/cache/` and used offline.

## How the engine fork works

| Option | Meaning |
|---|---|
| `OpponentMode` GM / BOT / NOOB | `BOT` makes every hook a no-op: pure Stockfish. |
| `FischerAggression` 0-100 | king-attack pressure, pawn storms, piece retention, less LMR and better move ordering for sharp moves of the side to move at root |
| `AntiHumanContempt` 0-100 | cp nudge in near-equal positions, fading out when decisive and in sparse endings |

Hooks: `evaluate.cpp` (`eval_adjust` before the tablebase clamp), `search.cpp` (root colour, LMR relief), `movepick.cpp` (quiet-move ordering bonus), options registered next to `UCI_ShowWDL` (`engine.cpp` on sf_17.1/18, `uci.cpp`/`ucioption.cpp` elsewhere). `apply_patches.py` anchors on code constructs, verifies each matches exactly once, and writes nothing unless all required hooks apply. Ready `git apply` patches: `engine/src/patches/`.

Python layers always search in `OpponentMode=BOT` when measuring the opponent (ACPL) or verifying a move, so profiling is never skewed by our own bias; the biased mode is only used to generate candidates.

## Expected-value formula (humans)

`EV(m) = (1-λ)·objective(m) + λ·Σ_r P_human(r|m)·value(m,r)` with λ = 0.55·(0.5+0.5·confidence), candidates within 40 cp of best, `P_human` from Maia/heuristic mixed with Tackle Box frequencies.

## Tests

`make test` (hook tests need nothing; chess-layer tests need python-chess).

## License

The Fischer Man is a derivative work of Stockfish and is distributed under the **GNU General Public License v3.0 or later**.

    The Fischer Man - an adaptive, opponent-profiling fork of Stockfish.
    Copyright (C) 2026 The Fischer Man contributors
    Based on Stockfish, Copyright (C) 2004-2026 The Stockfish developers (see AUTHORS file)

    This program is free software: you can redistribute it and/or modify it under the terms of
    the GNU General Public License as published by the Free Software Foundation, either version 3
    of the License, or (at your option) any later version. This program is distributed in the hope
    that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for
    more details. You should have received a copy of the GNU General Public License along with this
    program. If not, see <https://www.gnu.org/licenses/>.

Full text in `LICENSE`. Anyone you give a binary to must be offered the corresponding source.
`engine/fallback/stockfish-19-lite.*` is Stockfish.js 19 (Chess.com, LLC / nmrugg), GPLv3, bundled unmodified; see its header.
