# ML setup

Owner: Aryan, from 29 November 2026, when Tanishq Arya handed over `ml/` and `docs/ml/`. Required Python: 3.12.

Run commands from the repository root. The core needs only the standard library at runtime, and Setuptools to install. The tests also need the pinned packages: CPU Torch from its own index first, then `ml/requirements-baseline.txt`. On Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r .\ml\requirements-baseline.txt
.\.venv\Scripts\python.exe -m pip install -e .\ml
.\.venv\Scripts\python.exe .\ml\scripts\check_contract.py
.\.venv\Scripts\python.exe -m unittest discover -s .\ml\tests -v
```

On Linux, on a Mac with Apple silicon or in WSL2, with Python 3.12 installed (torch 2.9.1 has no build for Intel Macs):

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
.venv/bin/python -m pip install -r ml/requirements-baseline.txt
.venv/bin/python -m pip install -e ./ml
.venv/bin/python ml/scripts/check_contract.py
.venv/bin/python -m unittest discover -s ml/tests -v
```

`Pipeline.md` lists every step from the CUAD source to an exported bundle. `V1_Experiment.md` states what model v1 is and when it replaces v0. `V1_FinalEvaluation.md` holds its results and the ship decision. The v1 training run installs `ml/requirements-train.txt`.

The tests are written for `unittest`. pytest runs them too (`python -m pytest ml/tests`) once you install it.

A fresh clone has no failures, but some tests skip, because they read folders that Git ignores. Each skip names its folder and the script that fills it:

- `models/cuad_clean_backbone/roberta-base/`: `python ml/scripts/prepare_cuad_training_assets.py`, a download of about 502 MB.
- `data/external/cuad_baseline/`: `python ml/scripts/prepare_cuad_baseline.py`, a download of about 447 MB: the authors' checkpoint archive and their small evaluator files.

With a folder in place, its tests run. With `models/cuad_clean_backbone/roberta-base/` in place, `test_candidate_api.py` also starts the backend app (`fastapi` and `backend/app`). For that, also run `pip install -r requirements.txt -c constraints.txt` from `backend/` in the same environment.

If Windows Application Control blocks scikit-learn's compiled modules on your machine, run the suite on Linux, for example in WSL2.

`StubAnalyzer` only accepts the exact bundled fixture. Its outputs have `mode=stub`, `origin=fixture` and null confidence. This is an integration sample, not an inference model. See `Interface.md` for the boundary with the app in `backend/`.

All source offsets use Unicode code points with an exclusive end. Never normalize, strip or rewrap source text after computing its hash and offsets. `.gitattributes` preserves the fixture's bytes across Git checkouts.

Commit code, small fixtures, configs and measured summaries. Keep data, weights, indexes, checkpoints and credentials outside Git. Use `git check-ignore` before downloads and inspect staged paths before every commit.
