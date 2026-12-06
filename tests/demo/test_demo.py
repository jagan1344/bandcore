"""The one-command demo runs end-to-end on the bundled sample data without a database server."""

import json
import subprocess
import sys

import pytest


@pytest.mark.slow
def test_demo_runs_on_sample_data(tmp_path):
    env_strip = {"BONDCORE_DATABASE_URL": ""}  # demo must not need the PostgreSQL URL
    import os

    # cp1252 is what Windows gives redirected output; the demo must still print its "·", "—" and "→".
    env = {**os.environ, **env_strip, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    proc = subprocess.run([sys.executable, "-m", "bondcore.demo", str(tmp_path)], capture_output=True, text=True, env=env,
                          timeout=180)
    assert proc.returncode == 0, proc.stderr[-2000:]
    rep = json.loads((tmp_path / "demo_report.json").read_text())
    assert rep["ingestion"]["documents"] > 0 and rep["ingestion"]["observations"] > 0
    assert rep["convention_reproduction_bp"]["max_abs"] < 0.01
    assert rep["out_of_sample"]["yield_bp"]["n"] > 0
    assert rep["elapsed_s"] < 180  # assignment: one-command run on sample data within 3 minutes


def test_demo_output_survives_a_non_utf8_stream():
    import io

    from bondcore import demo

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    saved = sys.stdout
    sys.stdout = stream
    try:
        demo._utf8_output()
        print("BondCore demo — · →")
        stream.flush()
    finally:
        sys.stdout = saved
    assert raw.getvalue().decode("utf-8").startswith("BondCore demo — · →")
