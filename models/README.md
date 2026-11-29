# Maia weights (optional)

Drop a Maia network exported to ONNX here as `models/maia-<elo>.onnx` (or pass `--maia FILE`).
Maia ships as lc0 `.pb.gz`; convert with lc0's tool:

    lc0 leela2onnx --input=maia-1500.pb.gz --output=models/maia-1500.onnx

Needs `pip install onnxruntime numpy`. On load the model is sanity-checked (1858-wide policy,
plausible opening move); if the check fails the built-in heuristic is used and the dashboard says why.
