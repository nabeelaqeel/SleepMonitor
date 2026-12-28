#!/usr/bin/env python3
"""Unattended overnight soak harness — NFR "System operates continuously for
8-hour overnight session without crash".

Replays data/sleep_data_realistic.csv through the real publisher
(publisher/publisher.py) as a subprocess. The publisher is env-configured, so
pacing needs no code change: PUBLISH_INTERVAL=60 gives one reading per minute
(≈8.8 h wall clock for the 526-row night) and LOOP_CSV=false makes it play the
CSV once and exit cleanly. --pace/--validate compress the same replay for
pre-launch validation.

Evidence streams, all captured without killing the run: harness MQTT
subscriber on patient/+/sleep/# + patient/+/session/#, ~30 s broker TCP probes,
publisher stdout (row/seq continuity, disconnects, tracebacks), stall
watchdog. SIGINT/SIGTERM unwind into a partial-data report — an interrupted
night still produces evidence. Clean scenario only (v1): the harness never
applies tc/netem and refuses to start while a netem qdisc is present on lo.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLISHER_SCRIPT = REPO_ROOT / "publisher" / "publisher.py"
DEFAULT_CSV = REPO_ROOT / "data" / "sleep_data_realistic.csv"
DEFAULT_OUT_ROOT = Path(__file__).resolve().parent / "soak_results"

REALTIME_PACE = 60.0  # the dataset's own ~1 reading/min cadence
MIN_REALTIME_HOURS = 7.9
PING_INTERVAL_S = 30.0
PING_ATTEMPTS = 2
PING_RETRY_GAP_S = 2.0
PRECHECK_ROUNDS = 3
PRECHECK_GAP_S = 3.0
TEARDOWN_GRACE_S = 20.0
SETTLE_S = 5.0

SUBSCRIPTIONS = [("patient/+/sleep/#", 1), ("patient/+/session/#", 1)]
PATIENT_TOPIC_RE = re.compile(
    r"^patient/(?P<patient_id>[^/]+)/(?P<kind>sleep|session)/(?P<leaf>[^/]+)$")
ROW_LOG_RE = re.compile(
    r"Row\s+(\d+)\s+seq=(\d+)\s+→\s+(patient/\S+)\s+"
    r"spo2=([\d.]+)\s+hr=([\d.]+)\s+\(QoS\s+(\d+)\)")
MY_SESSION_RE = re.compile(r"session=([0-9a-f-]{36})")
LOG_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})")
PUB_DISCONNECT_RE = re.compile(r"Unexpected disconnection")
PUB_ERROR_RE = re.compile(
    r"Traceback \(most recent call last\)|Could not connect to broker|Connection refused")
NETEM_SHOW_CMD = ["tc", "qdisc", "show", "dev", "lo"]


def log(msg):
    """Print a time-prefixed progress line to stdout."""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def parse_topic(topic: str):
    """Return (patient_id, kind, leaf) for a namespaced patient topic, else None."""
    m = PATIENT_TOPIC_RE.match(topic)
    return (m.group("patient_id"), m.group("kind"), m.group("leaf")) if m else None


def sha256_file(path):
    """Return the SHA-256 of a file streamed in 1 MiB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, obj):
    """Write pretty, key-sorted JSON atomically."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def write_csv(path: Path, header, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def count_csv_rows(path: Path) -> int:
    """Count data rows (pd.read_csv length semantics) without pulling pandas."""
    with open(path, newline="") as f:
        return max(0, sum(1 for _ in csv.reader(f)) - 1)


def broker_version() -> str:
    """Best-effort mosquitto version from the local binary; 'unknown' when absent."""
    try:
        proc = subprocess.run(["mosquitto", "-h"], capture_output=True, text=True, timeout=10)
        m = re.search(r"mosquitto version (\S+)", (proc.stdout or "") + (proc.stderr or ""))
        return m.group(1) if m else "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def netem_active() -> str:
    """Read-only tc guard: 'clean' | 'netem-present' | 'tc-unavailable'."""
    try:
        out = subprocess.run(NETEM_SHOW_CMD, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "tc-unavailable"
    return "netem-present" if "netem" in out else "clean"


def ping_broker(host: str, port: int, attempts: int = PING_ATTEMPTS) -> bool:
    """TCP reachability probe; a second quick attempt so one transient blip is not counted."""
    for attempt in range(attempts):
        try:
            with socket.create_connection((host, port), timeout=3):
                return True
        except OSError:
            if attempt < attempts - 1:
                time.sleep(PING_RETRY_GAP_S)
    return False


def missing_ranges(expected: int, seen: set[int]) -> list[str]:
    """Compact 'a' / 'a-b' description of the seq values missing from a complete 0..expected-1 set."""
    missing = sorted(set(range(expected)) - seen)
    ranges = []
    for _, grp in itertools.groupby(enumerate(missing), lambda t: t[1] - t[0]):
        idxs = [v for _, v in grp]
        ranges.append(str(idxs[0]) if len(idxs) == 1 else f"{idxs[0]}-{idxs[-1]}")
    return ranges


def compute_verdict(m: dict, realtime: bool) -> tuple[str, list[str]]:
    """Pure verdict gate. Collects every failing reason; duration gate applies in real-time only."""
    reasons = []
    if m["readings_published"] != m["readings_expected"]:
        reasons.append(
            f"readings_published {m['readings_published']} != expected "
            f"{m['readings_expected']}")
    if m["fatal_exceptions"]:
        reasons.append(f"{m['fatal_exceptions']} fatal exception event(s)")
    if m["broker_pings_failed"]:
        reasons.append(f"{m['broker_pings_failed']} broker reachability ping(s) failed")
    if m["session_end_total_readings"] is not None and \
            m["session_end_total_readings"] != m["readings_published"]:
        reasons.append(
            "session/end totalReadings "
            f"({m['session_end_total_readings']}) != publisher-log readings "
            f"({m['readings_published']})")
    if realtime and m["wall_clock_hours"] < MIN_REALTIME_HOURS:
        reasons.append(
            f"wall_clock_hours {m['wall_clock_hours']:.2f} < {MIN_REALTIME_HOURS} "
            "(real-time duration gate)")
    if m["interrupted"] and m["readings_published"] != m["readings_expected"]:
        reasons.append(
            f"interrupted by signal with only {m['readings_published']} of "
            f"{m['readings_expected']} readings published — partial evidence retained")
    if not reasons:
        if realtime:
            reasons.append(
                "all readings published; zero fatal exceptions; all broker pings OK; "
                f"wall_clock ≥ {MIN_REALTIME_HOURS} h")
        else:
            reasons.append(
                "all readings published; zero fatal exceptions; all broker pings OK; "
                f"compressed validation (--pace {m['pace_s']:g}s per reading) so the "
                f"{MIN_REALTIME_HOURS} h real-time duration gate was not applied")
        return "pass", reasons
    if not realtime:
        reasons.append(
            f"note: compressed validation (--pace {m['pace_s']:g}s per reading) — the "
            f"{MIN_REALTIME_HOURS} h real-time duration gate was not applied")
    return "fail", reasons


def render_report_md(r: dict) -> str:
    """One-page human summary beside report.json."""
    lines = [
        "# Overnight Soak — continuous-operation NFR evidence",
        "",
        f"**Verdict: {str(r.get('verdict', '?')).upper()}**",
        "",
        f"Scenario: {r.get('scenario', 'clean')} (no tc/netem applied by this harness) · "
        f"Mode: {r.get('mode', '?')} · Broker: {r.get('broker', '?')}",
        "",
        "| field | value |",
        "|---|---|",
        f"| started_at | {r.get('started_at', '?')} |",
        f"| ended_at | {r.get('ended_at', '?')} |",
        f"| wall_clock_hours | {r.get('wall_clock_hours', 0):.4f} |",
        f"| readings published / expected / acked | "
        f"{r.get('readings_published', '?')} / {r.get('readings_expected', '?')} / "
        f"{r.get('readings_acked', '?')} |",
        f"| identity | {r.get('identity', '?')} |",
        f"| reconnects / exceptions (fatal) | {r.get('reconnects', '?')} / "
        f"{r.get('exceptions', '?')} ({r.get('fatal_exceptions', '?')}) |",
        f"| broker pings ok / failed | {r.get('pings_ok', '?')} / "
        f"{r.get('broker_pings_failed', '?')} |",
        f"| publisher exit code | {r.get('publisher_exit_code', '?')} |",
        f"| seq gaps | {', '.join(r['seq_gaps']) if r.get('seq_gaps') else 'none'} |",
        f"| interrupted | {r.get('interrupted', False)} |",
        "",
        "## Verdict reasons",
        "",
    ]
    lines += [f"- {reason}" for reason in r.get("verdict_reasons", ["(none recorded)"])]
    lines += [
        "",
        "## Evidence",
        "",
        "Same directory: `report.json` (this summary's source), `meta.json` "
        "(config/hashes/broker version), `readings_published.csv` (publisher-log rows), "
        "`readings_received.csv` (harness-subscriber deliveries), `events.csv`, and the "
        "raw `publisher_stdout.log`.",
        "",
        "## Reproduce",
        "",
        "```bash",
        ".venv-dev/bin/python benchmark/run_soak.py             # real-time overnight (≈8.8 h)",
        ".venv-dev/bin/python benchmark/run_soak.py --validate  # compressed validation (≈9 min)",
        "```",
        "",
        "SIGINT/SIGTERM stop the run and still write a partial-data report.",
        "The harness never touches tc/netem; if a leftover qdisc is ever found on lo, "
        "clear it before rerunning: `sudo tc qdisc del dev lo root && tc qdisc show dev lo`.",
        "",
    ]
    return "\n".join(lines)


def write_report(out_dir: Path, report: dict) -> tuple[Path, Path]:
    """Write report.json + report.md and return their paths."""
    write_json(out_dir / "report.json", report)
    md_path = out_dir / "report.md"
    md_path.write_text(render_report_md(report))
    return out_dir / "report.json", md_path


class SoakHarness:
    """Drives one publisher subprocess and monitors it to a structured verdict."""

    def __init__(self, args):
        if args.broker_host:
            os.environ["MQTT_HOST"] = args.broker_host
        if args.broker_port:
            os.environ["MQTT_PORT"] = str(args.broker_port)
        self.host = os.getenv("MQTT_HOST", "mosquitto")
        self.port = int(os.getenv("MQTT_PORT", "1883"))
        self.user = os.getenv("MQTT_USER", "")
        self.password = os.getenv("MQTT_PASSWORD", "")
        self.csv_path = Path(os.getenv("SOAK_CSV", str(DEFAULT_CSV)))
        # Distinct soak identity: a demo publisher running in parallel keeps its own
        # client_id instead of a mutual-eviction war on sleep-publisher-patient-001.
        self.patient_id = args.patient_id or "patient-soak-001"
        self.device_id = args.device_id or "sleepband-soak-001"

        self.pace = REALTIME_PACE if args.pace is None else args.pace
        self.realtime = self.pace == REALTIME_PACE
        self.mode = "real-time" if self.realtime else "compressed"
        self.out_root = args.out_dir

        self._lock = threading.Lock()
        self.events = []
        self.published_rows = []          # (log_ts, row_idx, seq, topic, qos, spo2, hr)
        self.published_seqs = set()
        self.my_session_id = None         # from the child's own identity log line
        self.received_rows = []           # (recv_ts, session_id, seq, topic, qos, duplicate)
        self.acked_seqs = set()           # (session_id, seq) — the ingest worker's dedup key
        self.duplicate_acked = 0
        self.foreign_session_ids = set()
        self.reconnects = 0
        self.pings_ok = 0
        self.pings_failed = 0
        self.fatal_exceptions = 0
        self.interrupted = False
        self.stall_detected = False
        self.session_start = None
        self.session_end = None
        self.pending_session_starts = []  # starts seen before the identity line was parsed

        self.t0 = None
        self.netem_start = "unknown"
        self.expected = None
        self.identity_explicit = bool(args.patient_id or args.device_id)
        self.child = None
        self.line_q = queue.Queue()
        self.reader = None
        self.subscriber = None
        self.sub_ready = threading.Event()
        self.stop = threading.Event()

    def record(self, category: str, detail: str, fatal: bool = False):
        """Append a timestamped event; fatal=True feeds the zero-fatal verdict gate."""
        with self._lock:
            self.events.append({
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "monotonic_s": round(time.monotonic() - self.t0, 3) if self.t0 else None,
                "category": category,
                "fatal": fatal,
                "detail": detail,
            })
            if fatal:
                self.fatal_exceptions += 1
        log(f"event[{category}]{(' FATAL' if fatal else '')}: {detail}")

    # ── publisher subprocess ─────────────────────────────────────

    def _child_env(self) -> dict:
        """Child env: inherit resolved config, force the soak's replay parameters."""
        env = os.environ.copy()
        env.update({
            "PUBLISH_INTERVAL": f"{self.pace:g}",
            # A loop would never terminate the night; single pass == the 526-row dataset.
            "LOOP_CSV": "false",
            "CSV_PATH": str(self.csv_path),
            "PATIENT_ID": self.patient_id,
            "DEVICE_ID": self.device_id,
            "PYTHONUNBUFFERED": "1",
        })
        return env

    def _pump_stdout(self):
        """Reader thread: stream the publisher's merged stdout/stderr into a queue."""
        try:
            for line in self.child.stdout:
                self.line_q.put(line.rstrip("\n"))
        finally:
            self.line_q.put(None)

    def _handle_line(self, line: str):
        with open(self.stdout_log, "a") as f:
            f.write(line + "\n")
        m = MY_SESSION_RE.search(line)
        if m:
            # The child's own identity line is the authoritative session attribution.
            with self._lock:
                self.my_session_id = m.group(1)
                pending = self.pending_session_starts
                self.pending_session_starts = []
            for start in pending:
                if start.get("sessionId") == self.my_session_id:
                    self.session_start = start
                    log("session/start reconciled to the child after the identity-line race")
                else:
                    with self._lock:
                        self.foreign_session_ids.add(start.get("sessionId"))
                    self.record("foreign_session_event",
                                f"session/start sessionId={start.get('sessionId')} "
                                f"(own session: {self.my_session_id})")
        m = ROW_LOG_RE.search(line)
        if m:
            row_idx, seq, topic, spo2, hr, qos = (
                int(m.group(1)), int(m.group(2)), m.group(3),
                float(m.group(4)), float(m.group(5)), int(m.group(6)))
            ts = LOG_TS_RE.match(line)
            info = parse_topic(topic)
            patient_id, tier = (info[0], info[2]) if info else (None, None)
            with self._lock:
                self.published_rows.append(
                    (ts.group(1) if ts else "", row_idx, seq, patient_id, tier,
                     topic, qos, spo2, hr))
                if seq in self.published_seqs:
                    self.record_unsafe("duplicate_published_seq", f"seq {seq} logged twice")
                else:
                    self.published_seqs.add(seq)
                self.last_progress = time.monotonic()
            return
        if PUB_DISCONNECT_RE.search(line):
            with self._lock:
                self.reconnects += 1
            self.record("publisher_disconnect", line.strip())
        elif PUB_ERROR_RE.search(line):
            self.record("exception", line.strip())

    def record_unsafe(self, category, detail, fatal=False):
        """record() for callers already holding the lock."""
        self.events.append({
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "monotonic_s": round(time.monotonic() - self.t0, 3) if self.t0 else None,
            "category": category,
            "fatal": fatal,
            "detail": detail,
        })
        if fatal:
            self.fatal_exceptions += 1

    # ── harness subscriber ───────────────────────────────────────

    def _start_subscriber(self):
        import paho.mqtt.client as mqtt

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"sleep-soak-harness-{os.getpid()}-{uuid.uuid4().hex[:6]}",
            protocol=mqtt.MQTTv5)
        if self.user:
            client.username_pw_set(self.user, self.password)
        client.on_connect = self._sub_on_connect
        client.on_disconnect = self._sub_on_disconnect
        client.on_message = self._sub_on_message
        # Unattended night: bounded retry beats giving up after one refused connect.
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.loop_start()
        for attempt in range(1, 11):
            try:
                client.connect(self.host, self.port, keepalive=60)
                break
            except (ConnectionRefusedError, OSError) as exc:
                log(f"subscriber connect retry {attempt}/10: {exc}")
                time.sleep(3)
        else:
            self.record("exception",
                        "harness subscriber could not connect after 10 attempts",
                        fatal=True)
            return
        # connect() returns at socket level before CONNACK is processed; the
        # child must not launch until the broker holds our subscriptions.
        if not self.sub_ready.wait(10):
            self.record("exception", "harness subscriber CONNACK timed out", fatal=True)
            return
        self.subscriber = client

    def _sub_on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            self.record("exception", f"harness subscriber connect refused: {reason_code}")
            return
        client.subscribe(list(SUBSCRIPTIONS))
        # Post-CONNACK: the SUBSCRIBE hits the broker before any later publish of
        # ours, so the child (launched only after this event) cannot race us.
        self.sub_ready.set()
        self.record("subscriber_connected", f"reason_code={reason_code}")

    def _sub_on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            with self._lock:
                self.reconnects += 1
            self.record("subscriber_disconnected",
                        f"unexpected (reason={reason_code}) — paho auto-reconnects")

    def _sub_on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode())
        except (ValueError, UnicodeDecodeError):
            self.record("exception", f"malformed payload on {msg.topic}")
            return
        info = parse_topic(msg.topic)
        if info is None:
            self.record("exception", f"unexpected topic {msg.topic}")
            return
        patient_id, kind, leaf = info
        if kind == "session":
            self._on_session_payload(msg.topic, payload)
            return
        seq = payload.get("seq")
        if seq is None:
            # Background stats heartbeats carry no seq; not part of the reading count.
            return
        sid = payload.get("sessionId")
        if self.my_session_id is not None and sid != self.my_session_id:
            # Traffic from a concurrently running foreign publisher: evidence, not ours.
            if sid not in self.foreign_session_ids:
                self.foreign_session_ids.add(sid)
                self.record("foreign_session_traffic",
                            f"readings from foreign session {sid} on {msg.topic}")
        recv_ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
        key = (sid, seq)
        with self._lock:
            duplicate = key in self.acked_seqs
            self.acked_seqs.add(key)
            self.duplicate_acked += 1 if duplicate else 0
            self.received_rows.append(
                (recv_ts, patient_id, sid, seq, msg.topic, leaf,
                 payload.get("qos"), duplicate))
        if duplicate:
            self.record("duplicate_delivery",
                        f"seq {seq} of session {sid} received again on {msg.topic}")

    def _on_session_payload(self, topic: str, payload: dict):
        # Foreign publishers' lifecycle events (or ours arriving before the
        # identity line is parsed) must not fail this soak run.
        event = topic.rsplit("/", 1)[-1]
        sid = payload.get("sessionId")
        own = self.my_session_id is not None and sid == self.my_session_id
        if not own:
            if event == "start" and self.my_session_id is None:
                # Might be ours: the identity line may not have been parsed yet.
                with self._lock:
                    self.pending_session_starts.append(payload)
                self.record("unattributed_session_start",
                            f"sessionId={sid} on {topic} — reconciled once the child's "
                            "identity line is parsed")
                return
            if sid and sid not in self.foreign_session_ids:
                self.foreign_session_ids.add(sid)
            self.record("foreign_session_event",
                        f"{topic} sessionId={sid} (own session: {self.my_session_id})")
            return
        if event == "start":
            self.session_start = payload
            return
        self.session_end = payload
        # The Last Will is the only own-session end the publisher did not write
        # itself — receiving it means our publisher died ungracefully.
        if payload.get("reason") != "clean shutdown":
            self.record("last_will_session_end",
                        f"reason={payload.get('reason')}", fatal=True)

    # ── monitor loop ─────────────────────────────────────────────

    def _drain_available(self) -> bool:
        """Handle queued lines until empty; True when the EOF sentinel was seen."""
        try:
            line = self.line_q.get(timeout=1.0)
        except queue.Empty:
            return False
        while True:
            if line is None:
                return True
            self._handle_line(line)
            try:
                line = self.line_q.get_nowait()
            except queue.Empty:
                return False

    def _on_signal(self, sig, _frame):
        log(f"signal {sig} received — stopping; partial report will be written")
        self.interrupted = True
        self.stop.set()
        if self.child is not None and self.child.poll() is None:
            # The publisher handles SIGTERM itself: clean unwind + session/end.
            self.child.terminate()

    def monitor(self):
        """Wait for publisher exit or stop signal, probing broker and watching for stalls."""
        stall_timeout = max(300.0, 10.0 * self.pace + 60.0)
        next_ping = time.monotonic() + PING_INTERVAL_S
        while not self.stop.is_set():
            eof = self._drain_available()
            if eof:
                break
            now = time.monotonic()
            if self.child.poll() is not None:
                if self.reader is not None:
                    self.reader.join(timeout=SETTLE_S)
                eof = self._drain_available()
                if not eof:
                    time.sleep(1.0)
                    self._drain_available()
                break
            if now - self.last_progress > stall_timeout and not self.stall_detected:
                self.stall_detected = True
                self.record("publisher_stall",
                            f"no publisher output for {stall_timeout:g}s — aborting an "
                            "unresponsive run", fatal=True)
                self.child.terminate()
                continue
            if now >= next_ping:
                ok = ping_broker(self.host, self.port)
                if ok:
                    self.pings_ok += 1
                else:
                    self.pings_failed += 1
                    self.record("broker_ping_failed",
                                f"TCP connect to {self.host}:{self.port} failed "
                                f"({PING_ATTEMPTS} attempts)")
                next_ping = now + PING_INTERVAL_S
            self.stop.wait(0.5)

    def teardown_child(self):
        """Stop the publisher gracefully on a stop signal; escalate only if it ignores SIGTERM.

        Grace must exceed the publisher's current inter-row sleep: after SIGTERM it
        finishes the in-flight sleep before its loop checks the shutdown flag.
        """
        if self.child.poll() is not None:
            return self.child.returncode
        grace = max(TEARDOWN_GRACE_S, self.pace + 15.0)
        log(f"waiting up to {grace:g}s for the publisher to unwind")
        self.child.terminate()
        deadline = time.monotonic() + grace
        while self.child.poll() is None and time.monotonic() < deadline:
            self.stop.wait(0.5)
        if self.child.poll() is None:
            self.child.kill()
            self.record("publisher_killed",
                        f"publisher ignored SIGTERM for {grace:g}s", fatal=True)
        return self.child.wait(timeout=10)

    def drain_until(self, deadline: float):
        while time.monotonic() < deadline:
            if self._drain_available():
                return
            self.stop.wait(0.2)

    # ── artifacts ────────────────────────────────────────────────

    def build_meta(self) -> dict:
        return {
            "started_at": self.started_at,
            "mode": self.mode,
            "pace_s": self.pace,
            "ping_interval_s": PING_INTERVAL_S,
            "scenario": "clean",
            "netem": "none — soak v1 applies no tc impairment",
            "netem_check_start": self.netem_start,
            "sudo_used": False,
            "csv_path": str(self.csv_path),
            "csv_rows": self.expected,
            "csv_sha256": sha256_file(self.csv_path) if self.csv_path.is_file() else None,
            "publisher_script": str(PUBLISHER_SCRIPT),
            "publisher_script_sha256": sha256_file(PUBLISHER_SCRIPT),
            "publisher_pid": self.child.pid if self.child else None,
            "harness_sha256": sha256_file(Path(__file__)),
            "harness_pid": os.getpid(),
            "broker": f"{self.host}:{self.port}",
            "broker_version": broker_version(),
            "mqtt_credentials": {"user_set": bool(self.user), "password_set": bool(self.password)},
            "patient_id": self.patient_id,
            "device_id": self.device_id,
            "publisher_env_overrides": {
                "PUBLISH_INTERVAL": f"{self.pace:g}", "LOOP_CSV": "false",
            },
            "python": sys.version.split()[0],
            "argv": sys.argv,
            "out_dir": str(self.run_dir),
        }

    def finalize(self) -> int:
        self.ended_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        wall_hours = (time.monotonic() - self.t0) / 3600.0
        exit_code = self.child.returncode if self.child else None
        completed = (not self.interrupted and not self.stall_detected
                     and exit_code == 0
                     and len(self.published_seqs) == self.expected)
        if exit_code not in (None, 0):
            self.record("publisher_exit_nonzero",
                        f"publisher exited with code {exit_code}", fatal=True)
        elif exit_code == 0 and len(self.published_seqs) < self.expected and not self.interrupted:
            self.record("publisher_exit_early",
                        f"publisher exited cleanly after {len(self.published_seqs)} of "
                        f"{self.expected} readings", fatal=True)
        if self.session_end is None and self.child is not None and \
                self.child.poll() is not None:
            # Give the broker's Last Will / final qos-1 session/end a moment to arrive.
            self.drain_until(time.monotonic() + SETTLE_S)

        with self._lock:
            exceptions = sum(1 for e in self.events if e["category"] == "exception")
            expected = self.expected if self.expected is not None else 0
            gaps = missing_ranges(expected, self.published_seqs)
            pings_failed = self.pings_failed
            fatal = self.fatal_exceptions
            if self.my_session_id is not None:
                acked = sum(1 for (sid, _seq) in self.acked_seqs
                            if sid == self.my_session_id)
            else:
                acked = 0
                self.events.append({
                    "ts": self.ended_at, "monotonic_s": None,
                    "category": "exception",
                    "fatal": False,
                    "detail": "child session id was never parsed — acked count unattributable",
                })
                exceptions += 1

        metrics = {
            "wall_clock_hours": wall_hours,
            "readings_expected": self.expected,
            "readings_published": len(self.published_seqs),
            "readings_acked": acked,
            "reconnects": self.reconnects,
            "exceptions": exceptions,
            "fatal_exceptions": fatal,
            "broker_pings_failed": pings_failed,
            "pace_s": self.pace,
            "interrupted": self.interrupted,
            "session_end_total_readings": (
                self.session_end.get("totalReadings") if self.session_end else None),
        }
        verdict, reasons = compute_verdict(metrics, self.realtime)

        report = {
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "wall_clock_hours": wall_hours,
            "readings_expected": self.expected,
            "readings_published": len(self.published_seqs),
            "readings_acked": acked,
            "reconnects": self.reconnects,
            "exceptions": exceptions,
            "fatal_exceptions": fatal,
            "broker_pings_failed": pings_failed,
            "verdict": verdict,
            "verdict_reasons": reasons,
            "scenario": "clean",
            "mode": self.mode,
            "pace_s": self.pace,
            "identity": f"{self.patient_id}/{self.device_id}",
            "broker": f"{self.host}:{self.port}",
            "publisher_exit_code": exit_code,
            "publisher_pid": self.child.pid if self.child else None,
            "publisher_session_id": self.my_session_id or (
                self.session_start.get("sessionId") if self.session_start else None),
            "session_end_received": self.session_end is not None,
            "session_end_total_readings": metrics["session_end_total_readings"],
            "completed_naturally": completed,
            "interrupted": self.interrupted,
            "stall_detected": self.stall_detected,
            "seq_gaps": gaps if self.expected is not None else [],
            "duplicate_acked": self.duplicate_acked,
            "foreign_sessions_observed": len(self.foreign_session_ids),
            "pings_ok": self.pings_ok,
            "netem_check_end": netem_active(),
            "run_dir": str(self.run_dir),
        }

        write_csv(self.run_dir / "readings_published.csv",
                  ["publisher_log_ts", "row_idx", "seq", "patient_id", "tier",
                   "topic", "qos", "spo2", "hr"],
                  self.published_rows)
        write_csv(self.run_dir / "readings_received.csv",
                  ["recv_ts", "patient_id", "session_id", "seq", "topic", "tier",
                   "qos", "duplicate"],
                  self.received_rows)
        with self._lock:
            events = [dict(e) for e in self.events]
        write_csv(self.run_dir / "events.csv",
                  ["ts", "monotonic_s", "category", "fatal", "detail"],
                  [(e["ts"], e["monotonic_s"], e["category"], e["fatal"], e["detail"])
                   for e in events])
        write_json(self.run_dir / "meta.json", self.build_meta())
        write_report(self.run_dir, report)

        log(f"soak finished — verdict={verdict} "
            f"published={report['readings_published']}/{self.expected} "
            f"acked={acked} wall={wall_hours:.3f}h")
        log(f"evidence: {self.run_dir}/report.json")
        return 0 if verdict == "pass" else 1

    # ── orchestration ────────────────────────────────────────────

    def preflight(self) -> list[str]:
        """Checks that must pass before the publisher is launched; returns refusal reasons."""
        reasons = []
        if not self.csv_path.is_file():
            reasons.append(f"dataset not found: {self.csv_path}")
            return reasons
        self.expected = count_csv_rows(self.csv_path)
        if self.expected != 526:
            reasons.append(
                f"dataset row count {self.expected} != expected 526 — refusing to bake a "
                "drifted dataset into the NFR evidence")
        if netem_active() == "netem-present":
            reasons.append("leftover netem qdisc on lo — clean scenario not guaranteed; "
                           "clear with: sudo tc qdisc del dev lo root, then verify with "
                           "tc qdisc show dev lo")
        reachable = False
        for _ in range(PRECHECK_ROUNDS):
            reachable = ping_broker(self.host, self.port)
            if reachable:
                break
            time.sleep(PRECHECK_GAP_S)
        if not reachable:
            reasons.append(f"broker unreachable at {self.host}:{self.port} "
                           "(start mosquitto, or pass --broker-host/--broker-port)")
        if not PUBLISHER_SCRIPT.is_file():
            reasons.append(f"publisher script not found: {PUBLISHER_SCRIPT}")
        return reasons

    def run(self) -> int:
        self.t0 = time.monotonic()
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.run_dir = self.out_root / f"soak_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        if self.run_dir.exists():
            self.run_dir = self.out_root / f"soak_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:4]}"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.stdout_log = self.run_dir / "publisher_stdout.log"
        self.last_progress = self.t0

        try:
            self.netem_start = netem_active()
            log(f"soak start — mode={self.mode} pace={self.pace:g}s/reading "
                f"broker={self.host}:{self.port}")
            log(f"scenario: clean (this harness applies no tc/netem; tc guard: "
                f"{self.netem_start})")

            refusals = self.preflight()
            if refusals:
                for r in refusals:
                    self.record("preflight_refused", r)
                self.child = None
                return self.finalize()

            log(f"identity: patient={self.patient_id} device={self.device_id}"
                + ("" if self.identity_explicit else
                   " (distinct soak default so a parallel demo publisher cannot "
                   "evict this client_id; --patient-id/--device-id to override)"))

            signal.signal(signal.SIGINT, self._on_signal)
            signal.signal(signal.SIGTERM, self._on_signal)

            self._start_subscriber()
            self.child = subprocess.Popen(
                [sys.executable, "-u", str(PUBLISHER_SCRIPT)],
                cwd=REPO_ROOT, env=self._child_env(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.reader = threading.Thread(target=self._pump_stdout, daemon=True)
            self.reader.start()
            log(f"publisher pid {self.child.pid} launched — "
                f"{self.expected} rows × {self.pace:g}s ≈ "
                f"{self.expected * self.pace / 3600:.2f} h")

            self.monitor()

            if self.child.poll() is None:
                self.teardown_child()
            self.drain_until(time.monotonic() + 2.0)
            self._stop_subscriber()
            return self.finalize()
        except (Exception, KeyboardInterrupt) as exc:  # an unattended harness must still leave its evidence
            import traceback
            self.record("harness_crash", "".join(
                traceback.format_exception(type(exc), exc, exc.__traceback__)).strip(),
                fatal=True)
            try:
                if self.child is not None and self.child.poll() is None:
                    self.child.terminate()
                self._stop_subscriber()
            except Exception:
                pass
            return self.finalize()

    def _stop_subscriber(self):
        if self.subscriber is None:
            return
        try:
            self.subscriber.disconnect()
        except Exception:
            pass
        self.subscriber.loop_stop()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Unattended overnight soak through the real publisher "
                    "(NFR: 8-hour continuous operation without crash).")
    ap.add_argument("--pace", type=float, default=None,
                    help="seconds per reading (compressed validation); "
                         "default 60 = real-time overnight")
    ap.add_argument("--validate", action="store_true",
                    help="shortcut for --pace 1 (≈9 min compressed validation)")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_ROOT,
                    help="root output directory (a soak_<timestamp> subdir is created)")
    ap.add_argument("--broker-host", default=None,
                    help="override MQTT_HOST for harness + publisher "
                         "(e.g. 127.0.0.1 for the host-venv flow)")
    ap.add_argument("--broker-port", type=int, default=None,
                    help="override MQTT_PORT for harness + publisher")
    ap.add_argument("--patient-id", default=None,
                    help="override PATIENT_ID (unique per concurrent publisher instance)")
    ap.add_argument("--device-id", default=None,
                    help="override DEVICE_ID (unique per concurrent publisher instance)")
    args = ap.parse_args(argv)
    if args.validate and args.pace is not None:
        ap.error("--validate and --pace are mutually exclusive")
    if args.pace is not None and args.pace <= 0:
        ap.error("--pace must be > 0")
    if args.validate:
        args.pace = 1.0

    # Host-venv runs need MQTT_HOST pointed at the native broker; the harness's
    # --broker-host flag sets it explicitly so the overnight command is self-contained.
    load_dotenv(REPO_ROOT / ".env.development")
    return SoakHarness(args).run()


if __name__ == "__main__":
    sys.exit(main())
