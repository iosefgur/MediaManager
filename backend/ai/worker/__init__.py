"""The AI worker program: a separate process on the PC. It talks to the API over HTTP (`/worker/*`) and
imports nothing from `backend.core`, so it needs no database driver. Start: `python -m backend.ai.worker`.

Everything except `models.py` and `clustering.py` runs without numpy and onnxruntime, so the claim loop
is tested with fake models.
"""
