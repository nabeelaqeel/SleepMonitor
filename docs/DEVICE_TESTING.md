# Device Testing Checklist

Manual QA for the installed APK (current build: `app/builds/SleepMonitor-0.1.0-release-*`).
Everything the automated suite cannot reach lives here — UI behaviour, the
Android SAF pickers, Bluetooth gaps, broker Last-Will fallout, and 12-hour
token expiry (a DB-free pytest suite covers the server logic; see
`tests/`, `ai/tests/`, `benchmark/tests/`).

Goal: turn the rows still marked **Untested** / "on-device check pending" in
`docs/PROJECT_OVERVIEW.md` into **Working**.

---

## Prerequisites

1. **Stack up** — run the terminals from `docs/RUN_TERMINAL.md`
   (postgres → ingest worker → auth API → echo → publisher), or the
   containerized stack from the README. On the container stack run
   `./deploy/bootstrap.sh` first (generates `MQTT_AUTH_SECRET` +
   `GARMIN_KEY_ENC_KEY`, syncs `mosquitto/passwd` + `mosquitto/acl`).
2. **Broker + API reachable** — phone and host on the same LAN. The app's
   addresses are `EXPO_PUBLIC_*` values baked into the APK at BUILD time
   from the gitignored `app/.env.development`: `EXPO_PUBLIC_BROKER_IP` /
   `EXPO_PUBLIC_MQTT_URL` via `app/config/appConfig.js` (consumer:
   `app/services/mqttService.js`), `EXPO_PUBLIC_API_URL` in
   `app/config/appConfig.js` (consumer: `app/auth/apiAuth.js`). Nothing on the
   phone or host retargets an installed build afterwards — before testing,
   verify the addresses baked into the current APK, or rebuild it with matching
   values (`deploy/build-apk.sh --env-file app/.env.development`).
   **No MQTT credentials are baked into the app**: on the locked stack the
   login response (and `GET /auth/mqtt-credentials`) supplies each account's
   derived credential; the laptop's anonymous broker needs none.
3. **Demo data flowing** — publisher streaming `data/sleep_data_realistic.csv`
   (tier rules live in `publisher/tier_rules.py`, so the app's tier card
   should agree exactly with what the publisher computes). For the dual-stream
   demo use the launcher: `./deploy/watch-up.sh --all` (entries in
   `deploy/watches.conf`; stop with `./deploy/watch-down.sh --all`).
   Set `PATIENT_ID` to the patient's account UUID — it is the topic namespace
   and the patient gate key.
4. **Demo credentials** (bcrypt-seeded in `api/db.py` `SEED_USERS`):
   `doctor@sleep.com`, `patient@sleep.com`, `admin@sleep.com`,
   `patient2@sleep.com` — all / `1234` (`patient2` is the seeded Garmin
   replay patient, unlinked until `POST /auth/link-doctor`). **On the locked
   stack run `./deploy/sync-mqtt-auth.sh` after any register/link/admin
   change** — the broker ACL is static until re-synced.
5. **AI demo (always on)** — `sleep-ai-demo` starts with the compose stack and
   every `AI_DEMO_INTERVAL` seconds publishes a retained band per
   `role='patient'` account: the demo patient (`AI_DEMO_PATIENT_ID`, default
   seeded `patient@sleep.com`) from the rotating synthetic night, every other
   account from its latest stored sleep session in Postgres. Stored readings
   are evaluated on a row-order epoch timeline (30 s per row) so dense nights
   pass the normal gates; a sparse/short night (e.g. the 41-row Garmin replay)
   is published as a best-effort real-model band with `limitedData: true` +
   `quality` metadata, and the app/PDF show a visible limited-data caveat.
   Skipped/logged only while no stored session exists at all (app keeps
   `Awaiting nightly analysis.`); `DATABASE_URL` must be set in
   `.env.development`; see `ai/README.md`. The legacy `--ai-demo` flag is a
   deprecated no-op.
6. **Garmin Connect method** — server must have `GARMIN_KEY_ENC_KEY` set in
   `.env.development` (bootstrap appends it if missing); otherwise
   `/garmin/*` answers 503 and the expanded Garmin form shows that error. On
   My Device the connection methods live in the single **Add a connection**
   card, which lists only source kinds not yet attached (`missing` derived
   from `watches[].sources[].kind`, `app/screens/DeviceScreen.js:431-449`);
   saving a Garmin key auto-adds a `garmin-<patient_uuid>` device and attaches
   `garmin_connect`, which hides the Garmin method row until its source is
   removed.

Mark each row ✅ / ❌ / n-a in the last column; log misses at the bottom.

---

## A. Install & launch

| # | Step | Expected | Result |
|---|------|----------|--------|
| A1 | Install the APK build | Installs, opens to the login screen | |
| A2 | Launch with **no API running** | Login fails with a reachable-network style error, app does not crash | |
| A3 | Grant Bluetooth/notification prompts on first launch | No phantom permission loops | |

## B. Auth

| # | Step | Expected | Result |
|---|------|----------|--------|
| B1 | Log in as `doctor@sleep.com` | Lands on the doctor roster | |
| B2 | Log in as `patient@sleep.com` | Lands on the patient home (live vitals) | |
| B3 | Wrong password | Rejected with the generic error; identical message for an email that does not exist (no user-enumeration leak) | |
| B4 | Force-quit and relaunch the app | Session persisted via AsyncStorage — no re-login within the 12 h JWT window | |
| B5 | Open the app >12 h after login (or clear the token) | Prompted to log in again | |

## C. Session & live vitals (patient)

| # | Step | Expected | Result |
|---|------|----------|--------|
| C1 | While the publisher streams, open Patient — Home | Live vitals cards update, SpO2 sparkline advances, tier card matches the publisher's tier | |
| C2 | Numbers plausibility | SpO2 within ~85–100%, HR 30–120, HRV tens of ms — no `NaN`, no frozen 35 ms HRV (the restored-HRV bug) | |
| C3 | Stop the publisher (`patient/<uuid>/session/end` arrives) | Session view stops cleanly; nothing publishes after end | |
| C4 | Keep app open with publisher down | Backoff reconnect churn is quiet; no battery-melting reconnect loop visualised | |
| C5 | While the publisher streams, watch the **Today** strip on Patient — Home | Day total and tier counts increase as readings arrive (live increment for each own measured reading, `app/context/SleepContext.js:582-592`); the next ~10 s `GET /readings/day` refresh replaces the counters with server truth — no double count after the refresh (`app/context/SleepContext.js:324-345`) | |
| C6 | Restart the publisher (same day), then stop it entirely; keep the app open on Home | Day counts are unchanged by the restart and **survive the session `end`** — the Today strip keeps the day's totals after the publisher stops (the live cards go stale while the day strip does not) and still matches `GET /readings/day` on refocus (`app/screens/HomeScreen.js:49-53`) | |
| C7 | Keep the app open across local midnight with the publisher running | At the first reading after 00:00 local the strip resets to the new day and refetches (`app/context/SleepContext.js:584-588`); with no reading the next 10 s refresh replaces the previous day's counters; a backgrounded-then-foregrounded app refreshes on resume (`:719-724`) | |
| C8 | Patient with no readings today → Home | Today strip shows `No readings yet today` and `—` for SpO2/HR/HRV — never `0` counts or `— / — / —` styled as data (`app/screens/HomeScreen.js:127-168`; `DAY_TEXT`, `app/config/displayText.js:97-109`) | |
| C9 | Device timezone ≠ UTC (e.g. `Asia/Kuala_Lumpur`, UTC+8) | The day window is device-local midnight → now (API `window.from` is the UTC instant of local midnight — e.g. `2026-12-31T16:00:00Z` for a 2027-01-01 local day); a reading just after local midnight counts in the new local day; rows from before local midnight never count (`app/context/daySummary.js:24-33`) | |
| C10 | Export the **Sleep report** PDF for a day with readings (patient Report export row) | The **Measured readings** table lists every stored reading of the day (up to 2,000); past 2,000 rows it prints `Showing the first 2000 of N measured readings.` while the summary cards still show the full day's counts (`app/services/exportSessionReport.js:172-179`; `SLEEP_REPORT_TEXT.truncationNote`, `app/config/displayText.js:196`) | |
| C11 | Read the QoS section of the same Sleep report PDF | The sleep-only note reads "Sleep (measured) data only — periodic statistics messages are excluded because they are not stored." under the QoS transmission summary; a day with no stored readings prints "No measured readings in this window." (`app/services/exportSessionReport.js:184,252`; `app/config/displayText.js:193-194`) | |
| C12 | Doctor — open a live patient detail and open Export PDF | The export sheet row is **Live session report** ("What's streaming now…", `EXPORT_SHEET_TEXT.liveSession`) — not the patient's Sleep report copy; Share and Save still export via the shared builder with `scopeLabel: 'Live session'`, `sessions: []` and the live timeline as readings; a session with no readings yet still exports (empty note + `--` cards); the QoS table is followed by the live-stats note instead of the sleep-only note and a timeline capped at 120 rows prints `Showing the last N of TOTAL session readings.` (`app/services/exportSessionReport.js:172-174,252`) (`app/screens/doctor/PatientDetailScreen.js:188-208,243-251`; `app/services/exportSessionReport.js:76-103`) | |
| C13 | Kill the API (or use an expired/401 token) while the publisher streams on Home | The Today strip keeps its last known values — no crash, no error screen; live MQTT readings keep bumping the day counts locally and the next successful fetch replaces them (`app/context/SleepContext.js:324-345,582-592`) | |

## D. Network metrics (patient — Network tab)

| # | Step | Expected | Result |
|---|------|----------|--------|
| D1 | Open Network while streaming | Delivery % tracks `seq` vs publisher stats; latency shows the `RTT/2` estimate via `echo.py` (patient-only ping; locked stack needs the account's derived `p-<uuid>` credential) | |
| D2 | Kill the echo responder briefly | Latency column degrades gracefully (no crash/NaN rendering) | |

## E. Alerts & recommendations

| # | Step | Expected | Result |
|---|------|----------|--------|
| E1 | Open Patient — Alerts while a Critical/Important reading crosses | Event appears with a human reason (e.g. "SpO2 critically low"), matching tier_rules wording | |
| E2 | Open Patient — Home with the stack running (no flag) | Demo patient (`patient@sleep.com`, `AI_DEMO_PATIENT_ID`) cycles healthy → monitor → apnea from the synthetic night; `patient2@sleep.com` / any other account shows the band computed by the real model from its latest stored sleep session once ingested (dense nights pass the normal gates on the 30 s/row order timeline; a sparse/short night such as the 41-row Garmin replay shows a best-effort band with a visible limited-data caveat on Home, Report, doctor detail and the Sleep Pattern Report/PDF), and `Awaiting nightly analysis.` only while no stored session exists at all (no synthetic data for non-demo patients); a newly ingested night appears within one `AI_DEMO_INTERVAL` | |

## F. Report & PDF export (patient — Report)

| # | Step | Expected | Result |
|---|------|----------|--------|
| F1 | Open Report for a session with data | Timeline chart renders; export sheet shows every row **frozen** while any export runs (re-entry guard) | |
| F2 | Share the PDF | `expo-sharing` hands off to Android sharesheet; the PDF opens in a viewer | |
| F3 | Save to device — first time | The one-time Downloads-folder grant opens; **on Android 11+ the picker may refuse the Downloads ROOT — select/create a subfolder inside it instead**; the grant works identically | |
| F4 | Save to device — second time | Saves silently into the granted folder (no picker), file appears in Files/Downloads | |
| F5 | Cancel mid-save (back out of the picker) | No success toast, no stray temp file left behind in the app's cache dir | |
| F6 | Pull the network cable mid-export (or kill the API) | Export failure surfaces an explicit alert to the user rather than a silent hang | |

## G. Doctor dashboards

| # | Step | Expected | Result |
|---|------|----------|--------|
| G1 | Patient list | Seeded roster renders with the live patient overlay | |
| G2 | Open the live patient detail | Live vitals + alerts for the streaming patient | |
| G3 | Doctor Alerts tab / session PDF export | Same export behaviour as the patient side (F1–F5) | |

## H. Resilience & lifecycle

| # | Step | Expected | Result |
|---|------|----------|--------|
| H1 | Kill the **publisher hard** (`kill -9`; a SIGTERM ends the session cleanly and no will is sent) mid-session, broker stays up | The broker publishes the publisher's Last Will — a `patient/<uuid>/session/end` with reason "publisher disconnected unexpectedly" — and ingest/app reflect the aborted session instead of silently stalling. (Killing the *broker* for LWT delivery is a false test: the will is published BY the broker and nothing delivers during its outage — that scenario lives in H2) | |
| H2 | Restart the broker, then the publisher | QoS 1/2 messages queued while down are redelivered and ingested; `session_stats` recovery counts make sense | |
| H3 | Background the app for minutes, return | The persistent MQTT session (per-install client id, `cleanSession: false`) resumes without losing the stream | |
| H4 | Rotate screen / dark mode on every screen | No layout explosions | |

## I. Pilot hardening — per-account isolation, Garmin/device UX, launcher

Run these on the **locked container stack** (broker auth + ACLs active; the
local anonymous dev broker has no isolation). Every check assumes
`./deploy/sync-mqtt-auth.sh` ran after the accounts/links were set up.

| # | Step | Expected | Result |
|---|------|----------|--------|
| I1 | Log in `patient@sleep.com`, check the login response / connection | Login returns `mqtt.username = p-00000000-0000-0000-0000-000000000002`; patient app connects and sees its own stream only | |
| I2 | Log in `patient2@sleep.com` on a second device (or same device after logout) | Connects with `p-…0004`; sees only its own namespace — never `patient@sleep.com`'s readings/alerts | |
| I3 | Doctor login while two streams run | Roster shows only linked patients; live view covers just linked patients (`GET /patients` ids); doctor never sees unlinked `patient2` before `link-doctor` + sync | |
| I4 | Doctor Network tab | Latency shows `—` (no `qos/ping` write for doctor/admin); no crash | |
| I5 | Admin live view (`admin@sleep.com`) | Sees `patient/+/sleep/#`, `patient/+/session/#`, `patient/+/recommendation`; Network latency shows `—` | |
| I6 | New account registered, **before** `sync-mqtt-auth.sh` | Broker rejects its derived credential / it cannot subscribe; after sync + reload it connects | |
| I7 | Patient with **no devices listed** → My Device | My Devices shows `No watch connected`; the single **Add a connection** card lists all three methods compactly — `Garmin Connect — nightly recorded`, `Connect IQ — live relay`, `Demo band — simulated/replay` (rows collapsed until tapped; only My Devices + My Doctor cards otherwise) | |
| I8 | Expand **Demo band — simulated/replay**: enter a device ID, Connect Watch | Watch card gains a `Demo band — simulated/replay` source row (meta `<device-id>`; not “Other devices”); the Demo band method row disappears from **Add a connection** (a method hides once its kind is attached); tap **Remove** on the source row → notice `Watch removed`, row disappears, the method reappears in **Add a connection** as a collapsed row (expand it by tapping) | |
| I9 | Expand **Garmin Connect — nightly recorded** (Add a connection): paste a Personal API key, Save | `garmin-<patient_uuid>` is added and attaches as a `Garmin Connect — nightly recorded` source on the watch card (meta `garmin-<patient_uuid>`, fetch status label); the Garmin method row disappears from **Add a connection**; key input cleared and never shown; `GET /garmin/status` reports `configured: true`, last4 only, and `last_fetch_status: "queued"` (no manual `venu3-001` bind for this path) | |
| I10 | My Device: tap **Remove** on the `Garmin Connect — nightly recorded` source row | Notice `Watch removed; Garmin key cleared`; row disappears (watch pruned if emptied); the Garmin method reappears in **Add a connection** with `Not configured` (`GET /garmin/status` → `configured: false`); re-saving a key works | |
| I11 | Garmin method with `GARMIN_KEY_ENC_KEY` unset on the server (no `garmin_connect` source yet so the method row is listed) | Expanded Garmin form shows the API's 503 "Garmin key storage not configured" error (login and live data unaffected) | |
| I12 | `./deploy/watch-up.sh --all` with both watches configured (manual `sleepband-001`/`venu3-001` binds for this launcher path; Garmin key path uses auto-created `garmin-<uuid>`) | Two `sleep-pub-*` containers start; both streams appear under their own namespaces; `watch-down.sh --all` removes them; a missing Garmin CSV aborts before any container starts | |
| I13 | `./deploy/sync-mqtt-auth.sh --dry-run` | Prints account counts + usernames only; no passwords; no files written | |
| I14 | Rotate `MQTT_AUTH_SECRET` (`./deploy/bootstrap.sh --rotate-mqtt-password`), then run the sync | Old credentials are rejected by the broker; after re-login / `GET /auth/mqtt-credentials` refresh the app reconnects; Python services need a restart to pick up the new secret | |
| I15 | Local anonymous dev path (`MQTT_AUTH_SECRET` unset) | Login returns `mqtt: null`; app connects anonymously; namespaced topics still work (no isolation — documented limitation) | |
| I16 | Save (or re-save) a Garmin key with both managed host cron lines installed (auto on each `staging` deploy via `deploy/garmin-worker-setup.sh`, or manually `./deploy/garmin-worker-setup.sh` — it installs `api/requirements.txt` + `publisher/requirements.txt` into `.venv-dev`; `docs/DEMO_SETUP.md` §6.2) and the morning watch sync done; wait ~1 min | The every-minute `--queued` worker (`status='active' AND last_fetch_status='queued'`, `garmin/patient_job.py:225-237,501-508,605-606`) consumes the row: `GET /garmin/status` moves `queued` → `ok` (or `no_data` if the Garmin cloud has no night yet — the morning `--all` retries at 07:17/09:17/12:17 `Asia/Kuala_Lumpur`, converted to server-local cron hours, pick it up); `ok` publishes that patient's night; while the row is still `queued` the visible Garmin card status label reads **Fetch queued** (`app/screens/DeviceScreen.js:52-59`), then `OK` / `No data`; `--queued --dry-run` leaves the row `queued` (`garmin/patient_job.py:324-333,414-420`); `--all` selects only due rows via `list_due_keys(night)` (`status='active' AND (last_fetch_night IS DISTINCT FROM <night> OR last_fetch_status IS DISTINCT FROM 'ok')`, `:70-71,207-223,607-608`), so retries skip patients already `ok` for the date and retry `no_data`/failures/other nights; no due rows prints `no due garmin_keys rows for <night> — nothing to do` and exits 0 (`:613-618`); a venv missing publisher deps records `publish_failed` with `ModuleNotFoundError: No module named 'paho'` in `logs/garmin-worker.log`; a host-run job whose broker host cannot resolve logs `[Errno -3] Temporary failure in name resolution` 10× and records `publish_failed` — compose-only `MQTT_HOST` `broker`/`mosquitto`/empty is rewritten to `127.0.0.1` (`garmin/patient_job.py:158-163,304`) and `DATABASE_URL` host `postgres` to `127.0.0.1` (`:166-185,580-596`); explicit hosts pass through | |
| I17 | Export a report PDF (patient Report day **Sleep report** row or doctor PatientDetail **Live session report** row — sheet copy `EXPORT_SHEET_TEXT.session` / `.liveSession`, `app/config/displayText.js:172-181`) | Summary cards read **Critical Events**, **Moderate Events**, **Low Priority Readings** (`TIERS`, `app/services/exportSessionReport.js:11-16,113-117`); the Current Tier badge, Tier Distribution bar labels and Reading Timeline tier column render Important → **Moderate** and Normal → **Low Priority** via `TIER_LONG_LABELS` (`app/config/displayText.js:20-25`; `app/services/exportSessionReport.js:133-138,140-148,163-170`, tier cell HTML-escaped at `:169`); the QoS Transmission Summary keeps the raw topic strings `patient/<uuid>/sleep/important` and `sleep/normal` (`:244-251`) | |
| I18 | After a recorded night has been ingested (Garmin job or earlier replay), **stop all publishers and reopen the patient app / return to Home** | Home shows the last night from Postgres (`GET /readings/latest`, `api/main.py:602-616`, `api/db.py:1499-1594`) — vitals/tier card with **Last synced** and the Alerts event log seeded without the replay running (Report is day-scoped — its counts/vitals/timeline come from `GET /readings/day` via `daySummary`, not the session seed); `curl -s http://localhost:8000/readings/latest -H "Authorization: Bearer <patient token>"` returns `{session: {...}}` (or `{session: null}` for an account with no persisted readings, which keeps the `Waiting...` placeholder). Cross-patient isolation: logging in as another patient never shows the first patient's session. When a newer live replay/publisher arrives it overrides the seeded state (`lastPublishedAt` guard, `app/context/SleepContext.js:309-316`); seeded `sessionStats` count persisted readings only (background-stats messages are not stored) | |

## J. Release-build sanity

| # | Step | Expected | Result |
|---|------|----------|--------|
| I1 | On the release APK: log in via LAN `http://<host>:8000` | Works — the release manifest deliberately allows cleartext to the LAN API | |
| I2 | Confirm no dev overlays/menus leak into the release UI | Only the production navigation graph | |
| I3 | `adb` uninstall + clean reinstall | Redux/AsyncStorage state fresh; first-run flow repeats cleanly | |

## K. Connect IQ onboarding & unified watch/source UI

Manual checklist for the in-app Connect IQ pairing flow and the unified
watch/source device model (`docs/design/ciq-in-app-onboarding-and-unified-devices.md`
§5.6, §7). Pairing can be simulated through the API:

```bash
curl -s -X POST http://localhost:8000/ciq/pair/request \
  -H 'Content-Type: application/json' \
  -d '{"client":"ciq-collector","version":1}'
# -> {"code":"XXXX-XXXX","expiresInSeconds":600}
```

**On-device evidence (2026-12-31, Venu 3, staging — A4 passed):** real-watch
pairing (code shown on the `PAIR WATCH` screen and read at wrist distance →
app confirm → watch claim `202` ×3 → `200` → `PAIRED`), unified watch/card
data via the API (one watch with `connect_iq` + `garmin_connect` sources),
and per-source remove → token revoke → upload `401` → `PAIRREVOKE` → re-pair
all worked on device (redacted results in the design note §10; staging
tunnel needs `CIQ_PUBLIC_BASE_URL` set or the claim returns `http://…`
endpoints — see `docs/DEMO_SETUP.md` §7.5). The final device-log copy
(`/tmp/opencode/sleepcollector-device-log-final-2328.txt`, local-only)
confirms the device-side revoke sequence (`SESSPOST event=start code=401` →
`PAIRREVOKE` → new code → `PAIRREQ`/`PAIRCLM 202×2`/`200` → `PAIRED` → 7 rows
`200`) and the early-exit caveat (exit on USB: `SESSPOST event=end code=-104`,
staging session `9a0cb506-f052-5ee6-b016-ea9859bb6882` has 7 readings,
`ended_at` NULL). The Result column below marks which checklist items that
run covered; remaining items are still manual app-UI/screenshot checks.

**Devices-page cleanup (Phase 2 UI):** the former three separate cards
(Garmin Connect, Add Connect IQ watch, Connect watch (simulated band)) are now
one **Add a connection** card with compact method rows that expand inline;
older card names in K2–K5 below refer to those expandable method forms.

| # | Step | Expected | Result |
|---|------|----------|--------|
| K1 | Log in as a fresh patient with no devices → My Device | "Add a connection" card lists all three methods compactly (`Garmin Connect — nightly recorded`, `Connect IQ — live relay`, `Demo band — simulated/replay`); My Devices shows `No watch connected` with its hint pointing at the options below | |
| K2 | Expand **Connect IQ — live relay** and tap **Pair watch** with the code input empty | Banner `Enter the pairing code shown on the watch`; no request sent | |
| K3 | Expand **Connect IQ — live relay**, enter an unknown or expired code (`AAAA-AAAA` or a code older than 10 min), tap **Pair watch** | Existing error banner shows the API detail verbatim (`Unknown pairing code` / `Pairing code expired` / `Invalid pairing code`); no alert dialog; input retained | |
| K4 | Mint a code with the curl request above, expand **Connect IQ — live relay**, enter `XXXX-XXXX`, tap **Pair watch** | Input clears; banner `Watch paired — waiting for the watch to claim`; device reloads to one watch card titled `My watch` with one source row `Connect IQ — live relay` and `ciq-<uuid>` meta; `GET /devices` shows one watch with one `connect_iq` source | **Covered on device 2026-12-31 (real watch, A4):** code read from the watch screen, entered and confirmed in the app; the watch claimed and uploaded 7 rows; `GET /devices` showed one watch with the `connect_iq` source (`ciq-0bd32fed…`, next to `garmin_connect:garmin-…0004`) |
| K5 | With that watch present, expand **Garmin Connect — nightly recorded** and save a Garmin Personal API key | Reload keeps ONE watch card (no second watch): two source rows, `Garmin Connect — nightly recorded` (meta `garmin-<uuid>`) and `Connect IQ — live relay` (meta `ciq-<uuid>`); the Garmin row appends the fetch status label once configured (`OK`, `Fetch queued`, …); `GET /devices` shows one watch with both sources | **Data shape verified via API on staging 2026-12-31:** the existing watch already carried `garmin_connect:garmin-…0004`; pairing attached `connect_iq` to the same watch card (screenshots still manual) |
| K6 | Add-card regression — watch present | The single "Add a connection" card renders regardless of existing watches and lists only still-missing methods; attached methods are absent (see K11) | |
| K7 | Bind a simulated band (`sleepband-001`) via **Demo band — simulated/replay** | Watch card gains a `Demo band — simulated/replay` source row with `sleepband-001` meta (not an `Other devices` row); `Other devices` only shows legacy flat rows not referenced by any watch source | |
| K8 | Remove each source separately: tap **Remove** on the Garmin source row, then on the Connect IQ source row | Garmin removal shows `Watch removed; Garmin key cleared`, Garmin status returns to `Not configured`, and the watch card keeps the Connect IQ row; removing the last source makes the watch card disappear (watch pruned server-side, `watches: []`) | **Connect IQ half covered on device 2026-12-31:** `DELETE /devices/ciq-0bd32fed…` → `{"removed":true,"garmin_key_cleared":false}`; watch's next session-start POST got `401` (`SESSPOST event=start code=401 ms=948`), cleared `ciq_*`, re-paired (`PAIRREVOKE`) and uploaded under `ciq-b093cad7…` (Garmin-source removal + prune UI still manual) |
| K9 | Doctor detail for a patient with one watch (two sources) | Exactly ONE chip labelled `watch.display_name \|\| Watch` (not one per source); flat `patient.devices` still drives the roster device count and live mapping (streaming patient still shows LIVE and live vitals) | |
| K10 | Doctor detail against an older API / roster row without `watches` (or `watches: []`) | Chips fall back to the existing `patient.devices` mapping (`d.display_name \|\| d.device_id`) and still render; live mapping is unaffected | |
| K11 | Bound method hidden + reappears on Remove: with one kind attached (e.g. after K4/K5), check **Add a connection**, then tap **Remove** on that source in the watch card | Attached method row is absent from the add card; after Remove + reload the row reappears in the add card as a collapsed row (expand it by tapping) | |
| K12 | Expand/collapse: with 2+ methods missing, tap a method row, then another, then the open row | Tapping expands that method's form inline (chevron up) while other rows stay compact; tapping another row switches (one expanded at a time); tapping the open row collapses it | |
| K13 | Every method row starts collapsed: attach two kinds (e.g. `garmin_connect` + `connect_iq` → only `demo_band` missing) and also check the fresh patient (all three missing, K1) | All listed method rows are compact until tapped, including the sole missing method (e.g. **Demo band — simulated/replay**); tapping expands that form inline, tapping again collapses it | |
| K14 | All-attached hint: attach all three kinds (sources) | "Add a connection" card is hidden; muted line `All connection methods added — remove a source to change it` appears below the watch cards; removing any source brings the card back with that method | |
| K15 | Demo-band bind lands as a watch source | `GET /devices` shows a `demo_band` source on the watch card (`Demo band — simulated/replay` row with its device ID); nothing for that ID appears under `Other devices` | |
| K16 | Old-API fallback: response without `watches` (or `watches: []`) with flat `devices` present; then with no watches and no devices | Flat devices render under My Devices and the add-card area is hidden (kinds unknown); with no watches and no devices the add card lists all three methods compactly | |
| K17 | Doctor chip unchanged by the cleanup | Doctor detail still shows one chip per watch from `GET /patients` `watches`, with the flat `patient.devices` fallback (K9/K10) | |

---

## Bug log

For each failure, one line: `build · step id · symptom · screenshot path`.
Batch them into a GitHub issue per milestone release; keep this file's
Results column as the running state, then update the matching rows in
`docs/PROJECT_OVERVIEW.md` when a defect ships fixed.
