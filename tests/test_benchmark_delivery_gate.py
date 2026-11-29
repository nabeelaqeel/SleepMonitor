"""Regression gate over the measured MQTT QoS delivery evidence.

The FYP NFR "Critical tier achieves 100% MQTT QoS 2 guaranteed delivery"
is backed by measured benchmark evidence in benchmark/results_v2/: 75
git-tracked sent/recv CSV pairs (experiments A/B/C × scenarios clean,
netem, outage-p25/p50/p75 × reps r01–r05; 536 readings per run, split
57 Critical / 191 Important / 288 Normal). These tests re-derive the
delivery claims from those CSVs so the claim and its evidence cannot
drift apart. The benchmark is NOT re-run here and no broker is
contacted — this file only audits already-recorded runs.

Join semantics matter: a sent CSV lists everything the publisher
emitted, split by kind ("reading" rows are the sensor readings;
"background" rows are the 52 session-statistics messages per run). A
recv CSV logs every message that arrived, carrying only
run_id/seq/t1_ns and no kind column (recv_B-outage-p25-r01.csv holds
541 rows against 536 readings). A reading is therefore counted as
delivered strictly by joining its seq into the recv seq set — never by
row position or raw row counts.

Experiments on record: A sends every reading at QoS 0 (baseline), B
routes by tier (Critical→2, Important→1, Normal→0 — the NFR
configuration), C sends everything at QoS 2. Both result directories
are git-tracked, so unlike tests/conftest.py's skip-when-service-absent
convention for live services, evidence loss FAILS here: a delivery
claim whose CSVs are gone is a regression, not a gap. The 12-run
benchmark/results_v2_sensitivity/ sweep (A/B/C × clean/netem × r01–r02,
110 readings each) shares the schema and is audited by the same gates.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_V2 = _REPO / "benchmark" / "results_v2"
_SENSITIVITY = _REPO / "benchmark" / "results_v2_sensitivity"

_SCENARIOS = ("clean", "netem", "outage-p25", "outage-p50", "outage-p75")
_REPS = tuple(f"r0{n}" for n in range(1, 6))
_SENT_HEADER = (
    "run_id", "experiment", "scenario", "position", "rep", "seq", "row",
    "kind", "tier", "qos", "t0_ns", "ack_ns", "warmup",
)
_RECV_HEADER = ("run_id", "seq", "t1_ns")


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _run_id(sent: Path) -> str:
    return sent.stem.removeprefix("sent_")


def _parse_run(sent: Path) -> tuple[str, str, str]:
    """(experiment, scenario, rep); scenario keeps its dashes (outage-p25)."""
    head, rep = _run_id(sent).rsplit("-", 1)
    experiment, scenario = head.split("-", 1)
    return experiment, scenario, rep


def _pairs(root: Path) -> list[tuple[Path, Path]]:
    pairs = []
    for sent in sorted(root.glob("sent_*.csv")):
        recv = root / sent.name.replace("sent_", "recv_", 1)
        assert recv.exists(), f"recv log missing for {sent.name} in {root}"
        pairs.append((sent, recv))
    return pairs


def _audit(sent: Path, recv: Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """(reading rows, missing rows) via the readings-only seq join."""
    readings = [r for r in _rows(sent) if r["kind"] == "reading"]
    recv_seqs = {int(r["seq"]) for r in _rows(recv)}
    missing = [r for r in readings if int(r["seq"]) not in recv_seqs]
    return readings, missing


def _loss_msg(readings: list[dict[str, str]], missing: list[dict[str, str]], run: str) -> str:
    seqs = sorted(int(r["seq"]) for r in missing)
    head = ", ".join(map(str, seqs[:20])) + (", ..." if len(seqs) > 20 else "")
    return (
        f"{run}: sent={len(readings)} delivered={len(readings) - len(missing)} "
        f"missing={len(missing)} missing_seqs=[{head}]"
    )


def test_v2_corpus_is_complete():
    """Evidence corpus intact: all 75 run pairs, with the pinned schema.

    The directory is git-tracked, so a vanished corpus or file fails the
    gate rather than skipping — evidence loss is treated like a delivery
    regression, and the schema pin makes silent benchmark-writer changes
    visible too.
    """
    assert _V2.is_dir(), f"evidence corpus missing: {_V2}"
    expected = {
        f"sent_{e}-{s}-{r}.csv" for e in ("A", "B", "C") for s in _SCENARIOS for r in _REPS
    }
    for prefix, header in (("sent", _SENT_HEADER), ("recv", _RECV_HEADER)):
        names = {name.replace("sent", prefix, 1) for name in expected}
        actual = {p.name for p in _V2.glob(f"{prefix}_*.csv")}
        assert actual == names, (
            f"results_v2 {prefix} corpus drifted: unexpected={sorted(actual - names)} "
            f"missing={sorted(names - actual)}"
        )
        for name in sorted(names):
            with (_V2 / name).open(newline="") as f:
                first = next(csv.reader(f))
            assert tuple(first) == header, f"unexpected {prefix} schema in {name}: {first}"


@pytest.mark.parametrize(
    "root",
    [
        pytest.param(_V2, id="results_v2"),
        pytest.param(_SENSITIVITY, id="sensitivity"),
    ],
)
def test_recv_logs_contain_no_duplicate_seqs(root: Path):
    """No run ever recorded a seq twice on arrival: QoS 2 delivered each
    reading exactly once and QoS 0 never re-delivered — duplicates would
    also corrupt every latency join built on these seqs."""
    for sent, recv in _pairs(root):
        seqs = [int(r["seq"]) for r in _rows(recv)]
        dups = len(seqs) - len(set(seqs))
        assert dups == 0, (
            f"{_run_id(sent)}: {dups} duplicate seq(s) in recv log "
            f"({len(seqs)} rows, {len(set(seqs))} unique)"
        )


def test_experiment_c_qos2_delivers_every_reading():
    """Experiment C (every reading at QoS 2) is lossless in all 25 runs:
    clean, netem and every outage severity deliver 536/536."""
    for sent, recv in _pairs(_V2):
        experiment, _scenario, _rep = _parse_run(sent)
        if experiment != "C":
            continue
        readings, missing = _audit(sent, recv)
        assert not missing, (
            f"QoS-2 readings were dropped under experiment C — "
            f"{_loss_msg(readings, missing, _run_id(sent))}"
        )


def test_b_clean_and_netem_deliver_every_reading():
    """Tier-aware routing (experiment B) loses nothing when the network
    is healthy: clean and netem runs deliver 536/536 in every run."""
    for sent, recv in _pairs(_V2):
        experiment, scenario, _rep = _parse_run(sent)
        if experiment != "B" or scenario not in ("clean", "netem"):
            continue
        readings, missing = _audit(sent, recv)
        assert not missing, (
            f"tiered QoS lost readings without any network fault — "
            f"{_loss_msg(readings, missing, _run_id(sent))}"
        )


def test_b_outage_losses_are_normal_qos0_only():
    """Outage losses in experiment B are confined to Normal-tier QoS 0
    readings, and Critical stays at 100% delivery in each of the 15
    outage runs (observed loss counts 42/35/14 at p25/p50/p75 are
    evidence, not the gate — the gate pins the tier/qos property)."""
    for sent, recv in _pairs(_V2):
        experiment, scenario, _rep = _parse_run(sent)
        if experiment != "B" or not scenario.startswith("outage"):
            continue
        readings, missing = _audit(sent, recv)
        assert missing, (
            f"{_run_id(sent)}: outage shed no traffic — the scenario looks "
            f"misconfigured, so this run proves nothing"
        )
        breakdown: dict[tuple[str, str], int] = {}
        for r in missing:
            breakdown[(r["tier"], r["qos"])] = breakdown.get((r["tier"], r["qos"]), 0) + 1
        off_tier = {k: n for k, n in breakdown.items() if k != ("Normal", "0")}
        assert not off_tier, (
            f"outage dropped readings above the sacrifice tier — "
            f"{_loss_msg(readings, missing, _run_id(sent))} "
            f"missing tier/qos breakdown={breakdown}"
        )
        critical = [r for r in readings if r["tier"] == "Critical"]
        critical_lost = [r for r in missing if r["tier"] == "Critical"]
        assert not critical_lost, (
            f"Critical readings lost under outage — {_run_id(sent)}: "
            f"critical delivered={len(critical) - len(critical_lost)}/{len(critical)} "
            f"(run totals: {_loss_msg(readings, missing, _run_id(sent))})"
        )


def test_sensitivity_sweep_fully_delivered():
    """The 12-run sensitivity sweep (A/B/C × clean/netem × r01–r02, 110
    readings each) shows zero loss — a small-scale cross-check that the
    v2 delivery result is not an artefact of one corpus size."""
    assert _SENSITIVITY.is_dir(), f"evidence corpus missing: {_SENSITIVITY}"
    for sent, recv in _pairs(_SENSITIVITY):
        readings, missing = _audit(sent, recv)
        assert not missing, (
            f"readings lost in the sensitivity sweep — "
            f"{_loss_msg(readings, missing, _run_id(sent))}"
        )
