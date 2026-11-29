.PHONY: engine test doctor demo clean
PY ?= python3

engine:            ## build the patched Stockfish fork -> engine/bin/fischer-man
	./engine/build.sh

test:              ## run the unit tests
	$(PY) -m unittest discover -s tests -t . -v

doctor:            ## check engine, libraries and models
	$(PY) main.py --doctor

demo:              ## self-contained game against a simulated GM
	$(PY) main.py --pgn data/fischer_sample.pgn --player "Bobby Fischer" --sim gm --color white

clean:
	rm -rf engine/build engine/bin/fischer-man data/cache/*.pgn
