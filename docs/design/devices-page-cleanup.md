# Design: Devices-page cleanup + `demo_band` watch source

Status: **IMPLEMENTED IN WORKING TREE (2026-12-31, `staging`, uncommitted;
commits on `staging` 2026-12-31 pending).** Addendum to
`docs/design/ciq-in-app-onboarding-and-unified-devices.md` (the unified
watch/source model it builds on). Scope: `app/screens/DeviceScreen.js`,
`api/` (`db.py`, `main.py`), `postgres/init/01_schema.sql`, tests and
`docs/DEVICE_TESTING.md`. Locked decisions untouched
(`publisher/tier_rules.py`, `benchmark/README.md`,
`mosquitto/mosquitto.conf`); `ingest/` unchanged; transport-honesty wording
unchanged (no QoS/transport claim changes). No API shape break.

## Implementation status (2026-12-31)

- Landed in the working tree on `staging` (uncommitted): `demo_band` source
  kind with the named `watch_sources_kind_check`
  (`postgres/init/01_schema.sql:79-80`, `api/db.py:148-149`) and the
  idempotent widening DO-block in `ensure_setup` before the backfill
  (`api/db.py:157-198`); `_WATCH_KINDS` includes `demo_band`
  (`api/db.py:605`); `_backfill_watches` third pass attaches every remaining
  un-sourced `devices` row as `demo_band` (`api/db.py:672-722`);
  `POST /devices/bind` calls `ensure_watch_source(patient_id, "demo_band",
  device_id)` after a successful bind (`api/main.py:513-530`);
  `DeviceScreen.js` single **Add a connection** card (`:621-871`) with
  `METHODS`/`METHOD_META` (`:33-50`), derived `missing`/`showAddCard`/
  `allAttached`/`activeMethod` (`:431-449`), `Demo band — simulated/replay`
  source label (`:133-178`) and the all-attached hint (`:615-619`).
- Verified on the tree: `tests/test_api_devices.py` extended (bind attaches
  `demo_band`, joins the existing unified watch, 409 adds no source, delete
  prunes the emptied watch, three-kind constraint migration idempotent,
  three-source backfill), `tests/test_api_garmin.py` fixture adjustments;
  full sweep **718 passed / 0 skipped**, `ruff` clean.
- Manual app-UI checklist rows K11–K17 are in `docs/DEVICE_TESTING.md` §K
  (screenshots still pending); the parent note's on-device A4 result stands
  (parent design note §10).
- **§6 open questions — answered 2026-12-31:** (1) accept a second
  demo-band device → second watch (documented in `docs/DATA_MODEL.md`);
  (2) Garmin key details stay status-only on the source row (the key/status
  form lives inside the expandable Garmin method); (3) one global
  all-attached hint below the watch cards; (4) legacy binds (e.g.
  `venu3-001`, `sleepband-001`) are labelled "Demo band — simulated/replay".

## 1. Current state (grounded)

- `app/screens/DeviceScreen.js:418` sets `showConnectOptions = devicesLoaded`,
  so after load the connect area always renders three separate cards:
  Garmin Connect status + key form (`:592-726`), Add Connect IQ watch code
  form (`:728-760`), Connect watch (simulated band) bind form (`:762-807`).
- Watch cards render from `GET /devices` `watches[].sources[]`
  (`DeviceScreen.js:520-539`); source labels are mapped in
  `WatchSourceRow` (`:114-165`), unknown kinds fall back to the raw `kind`
  string (`:118-122`). Flat `devices` not referenced by any watch source
  render under "Other devices" (`:420-424`, `:540-554`).
- `fetchDevices()` returns `{devices, watches}` (`app/auth/apiAuth.js:413-416`);
  `bindDevice` (`:425-434`), `deleteDevice` (`:438-443`),
  `confirmCiqPairing` (`:447-455`).
- `watch_sources.kind CHECK (kind IN ('garmin_connect','connect_iq'))`
  (`postgres/init/01_schema.sql:76-84`, mirrored in `api/db.py:143-155`).
  `_WATCH_KINDS = ("garmin_connect", "connect_iq")` (`api/db.py:562`);
  `_attach_watch_source` picks the oldest watch lacking that kind else
  creates one, idempotent per `device_id` (`:565-626`).
- `PUT /garmin/key` -> `bind_device` + `ensure_watch_source(..., "garmin_connect")`
  (`api/main.py:637-638`); `/ciq/pair/confirm` attaches `connect_iq`
  (`api/db.py:986`); `POST /devices/bind` only creates/refreshes a flat
  `devices` row (`api/main.py:513-527`, `api/db.py:501-544`) -- the unified
  watch does not know it, so a demo-band bind renders under "Other devices".
- Backfill `_backfill_watches` (`api/db.py:629-665`) maps `garmin-%` ->
  `garmin_connect`, `venu3-ciq-001` -> `connect_iq`; all other legacy rows
  stay unmapped. Constraint-widening precedent: the `users_role_check`
  drop/re-add in `ensure_setup` (`api/db.py:207-238`).

## 2. Model extension -- `demo_band` source kind

- Add `demo_band` to the `watch_sources.kind` CHECK in both DDL copies
  (`postgres/init/01_schema.sql:79`, `api/db.py:148`) and to `_WATCH_KINDS`
  (`api/db.py:562`).
- Idempotent migration for existing DBs in `ensure_setup`: drop any
  `watch_sources_kind_check(_[0-9]+)?` constraint (same DO-block pattern as
  `api/db.py:214-238`), then add one named
  `watch_sources_kind_check CHECK (kind IN ('garmin_connect','connect_iq','demo_band'))`.
  Widening only -- no revalidation can fail; re-running is a no-op.
- `POST /devices/bind`: after `bind_device` succeeds, call
  `ensure_watch_source(patient_id, "demo_band", device_id)` in the handler
  (mirrors `api/main.py:637-638`); create watch if none, same-patient rebind
  is idempotent (`_attach_watch_source` returns the existing row,
  `api/db.py:576-582`). Response shape unchanged.
- Backfill rule: after the existing `garmin-%` and `venu3-ciq-001` passes,
  attach every remaining `devices` row with no `watch_sources` row as
  `demo_band` (ordered by `created_at, device_id`; oldest watch lacking that
  kind, else new watch). Result: every bound device belongs to a watch;
  "Other devices" becomes an edge case only (old API / unmapped rows).
- Multi-device edge: `PRIMARY KEY (watch_id, kind)` allows one `demo_band`
  per watch; a second demo device id creates a second watch. Acceptable
  (the "1 watch only" guidance keeps it rare) -- see open question 1.
- API stays additive-compatible: `sources[].kind` gains one value; old app
  builds display the raw string (`DeviceScreen.js:122`), no crash.

## 3. UI design (`DeviceScreen.js`)

**Attached kinds.** Flatten `watches[].sources[].kind` into a set.
`METHODS = ['garmin_connect','connect_iq','demo_band']`; `missing = METHODS
not in attached`. Server truth only -- no local memory of what was shown.

**One consolidated connect area** replaces the three cards
(`DeviceScreen.js:590-808`), titled **"Add a connection"**:

- Lists only missing methods as compact selectable rows (label + one-line
  description): "Garmin Connect -- nightly recorded" / "Connect IQ -- live
  relay" / "Demo band -- simulated/replay".
- Every method row starts collapsed; tapping a row expands that method's
  existing form inline, one expanded at a time (`expandedMethod` state —
  expansion happens only on tap, owner decision 2027-01-01). Keep
  existing form internals and handlers
  (`handleSaveGarmin` `:333-361`, `handlePairCiq` `:270-290`, `handleBind`
  `:248-268`) largely as-is; keep the Garmin key-status box verbatim inside
  its expanded form.
- Hiding is per method: when a kind is attached, its row is absent; it
  reappears when that source's existing Remove is used
  (`DELETE /devices/{id}` -> `load()`, `DeviceScreen.js:381-407`).
- All three attached: hide the card entirely; show one muted hint in the
  watch card: "All connection methods added -- remove a source to change it".
- Source row for `demo_band`: label "Demo band -- simulated/replay"; keep
  the existing Garmin fetch-status suffix on the `garmin_connect` source row
  (`DeviceScreen.js:137-144`). "Other devices" section stays conditional on
  `otherDevices.length > 0` (`:540-554`).
- Empty state (no watch yet): the "Add a connection" card is the primary
  call-to-action with all three methods listed compactly; keep the small
  "No watch connected" card (`:557-574`) with its hint pointing to it.
- Old-API fallback (`watches` absent/empty): if flat `devices` exist, do not
  show the add area (kinds unknown); if none exist, show all three methods.
  This preserves today's behavior for legacy/old-API data.
- Doctor view: unchanged (one chip per watch, `PatientDetailScreen.js`
  per parent note §5.6).

## 4. Tests / acceptance

Backend pytest (`tests/test_api_devices.py`, plus pairing tests where
relevant):

- `POST /devices/bind` attaches `demo_band`; `GET /devices` `watches` shows
  it; rebind same patient idempotent (one source, `display_name` refreshed);
  cross-patient bind still 409 and adds no source.
- Backfill: seed `garmin-<uuid>`, `venu3-ciq-001`, `sleepband-001`; run
  `ensure_setup` twice -> one watch with three sources, no duplicates;
  existing `test_backfill_attaches_legacy_garmin_and_ciq_once`
  (`tests/test_api_devices.py:86`) updated for the third rule.
- Constraint migration: create a `watch_sources` with the old two-kind
  CHECK, run `ensure_setup` -> demo_band insert succeeds, rerun no-op.
- `DELETE /devices/{demo_band id}` prunes an emptied watch and the Add row
  reappears on next `GET /devices`.
- Existing device/garmin/pairing tests stay green:
  `.venv-dev/bin/python -m pytest tests/test_api_devices.py tests/test_api_garmin.py tests/test_api_pairing.py tests/test_ciq_pairing.py -q`
  then the standing sweep and `ruff check api ingest publisher garmin tests`
  as in the parent note §7.

App manual checklist (no JS test harness): add to `docs/DEVICE_TESTING.md`
§K rows -- bound method hidden and reappears on Remove; single add-card
expand/collapse (every row starts collapsed; tap to expand one at a time);
all-attached hint;
demo-band bind lands as a watch source (not "Other devices"); old-API
fallback with flat devices hides the add area; doctor chip unchanged.

## 5. Phases + specialists

1. **backend-dev**: `postgres/init/01_schema.sql`, `api/db.py` (kind list,
   constraint migration, backfill, `ensure_watch_source` call), `api/main.py`
   bind handler, `tests/test_api_devices.py`. Deploy backend first.
2. **app-dev**: `DeviceScreen.js` (derived `missing`, consolidated card,
   `demo_band` source label); `apiAuth.js` needs no shape change;
   `docs/DEVICE_TESTING.md` checklist rows.
3. **fyp-doc-reviewer**: cross-refs in `docs/AUTH_API.md`,
   `docs/DATABASE.md`, `docs/DATA_MODEL.md`, `docs/DEMO_SETUP.md`, and a
   pointer from the parent design note.

Single deploy order: backend first (old app keeps working, new kind shown raw
until app update), app second. No API break.

## 6. Open questions

1. Second demo-band device id creates a second watch (PK `watch_id, kind`):
   accept as-is, or reject with 409 "One demo band per patient"? Recommended:
   accept, document in DATA_MODEL.
   **Answered 2026-12-31:** accept — a second demo device creates a second
   watch, documented in `docs/DATA_MODEL.md` and `docs/DATABASE.md`.
2. Garmin key details (last4, expiry, last fetch night) live only in the
   now-hidden form when bound. Keep just fetch status on the source row, or
   add a compact details line/hint under it?
   **Answered 2026-12-31:** keep just the fetch-status suffix on the source
   row; the key/status form is inside the expandable Garmin method.
3. "All connection methods added" hint with multiple watches: show on each
   watch card, or only when exactly one watch exists?
   **Answered 2026-12-31:** one global hint below the watch cards
   (`allAttached`, shown once when all three kinds are attached).
4. Backfill maps arbitrary legacy ids (e.g. `venu3-001`) to `demo_band` --
   confirm the "Demo band -- simulated/replay" label is acceptable for them.
   **Answered 2026-12-31:** acceptable — legacy binds are labelled
   "Demo band — simulated/replay".
