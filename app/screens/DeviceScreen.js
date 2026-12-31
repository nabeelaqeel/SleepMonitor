import { useState, useCallback } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  ActivityIndicator,
  StyleSheet,
  ScrollView,
  RefreshControl,
} from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { useFocusEffect } from '@react-navigation/native';
import { MaterialCommunityIcons } from '@expo/vector-icons';
import {
  fetchDevices,
  bindDevice,
  deleteDevice,
  linkDoctor,
  getMyDoctor,
  unlinkDoctor,
  fetchGarminStatus,
  saveGarminKey,
  deleteGarminKey,
  confirmCiqPairing,
} from '../auth/apiAuth';

// Mirrors the last known doctor so the card paints on remounts; a successful
// /auth/my-doctor read is authoritative and clears it when unlinked, while
// request failures keep it so the card survives offline.
const LINKED_DOCTOR_KEY = 'linked_doctor';

const METHODS = ['garmin_connect', 'connect_iq', 'demo_band'];
const METHOD_META = {
  garmin_connect: {
    label: 'Garmin Connect — nightly recorded',
    description: 'Recorded overnight data via your Garmin Personal API key',
    icon: 'watch-variant',
  },
  connect_iq: {
    label: 'Connect IQ — live relay',
    description: 'Pair a watch using the code shown on its screen',
    icon: 'access-point',
  },
  demo_band: {
    label: 'Demo band — simulated/replay',
    description: 'Bind a simulated SleepMonitor band by device ID',
    icon: 'watch-variant',
  },
};

const GARMIN_FETCH_STATUS_LABELS = {
  ok: 'OK',
  queued: 'Fetch queued',
  no_data: 'No data',
  auth_failed: 'Key invalid',
  rate_limited: 'Rate limited',
  publish_failed: 'Publish failed',
};

function formatGarminFetchStatus(status) {
  if (!status) return 'Not fetched yet';
  const code = String(status);
  if (GARMIN_FETCH_STATUS_LABELS[code]) return GARMIN_FETCH_STATUS_LABELS[code];
  if (code.startsWith('adapter_refused:')) {
    const detail = code.slice('adapter_refused:'.length).trim();
    return detail ? `Adapter refused (${detail})` : 'Adapter refused';
  }
  return code.replace(/_/g, ' ');
}

function garminFetchStatusColor(status) {
  if (!status) return '#9ca3af';
  const code = String(status);
  if (code === 'ok') return '#4ade80';
  if (code === 'auth_failed' || code === 'publish_failed') return '#f87171';
  if (
    code === 'queued' ||
    code === 'no_data' ||
    code === 'rate_limited' ||
    code.startsWith('adapter_refused:')
  ) {
    return '#fbbf24';
  }
  return '#9ca3af';
}

function formatDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString();
}

function DeviceRow({ device, removing, removeDisabled, error, onRemove }) {
  return (
    <View style={styles.deviceRow}>
      <View style={styles.deviceIcon}>
        <MaterialCommunityIcons name="watch-variant" size={22} color="#818cf8" />
      </View>
      <View style={{ flex: 1 }}>
        <Text style={styles.deviceName}>{device.display_name || 'Unnamed watch'}</Text>
        <Text style={styles.deviceMeta}>
          {device.device_id}
          {device.created_at ? ` · connected ${formatDate(device.created_at)}` : ''}
        </Text>
        {!!error && (
          <View style={styles.rowError}>
            <MaterialCommunityIcons name="alert-circle-outline" size={12} color="#f87171" />
            <Text style={styles.rowErrorText}>{error}</Text>
          </View>
        )}
      </View>
      <View style={styles.deviceActions}>
        <View style={styles.boundBadge}>
          <Text style={styles.boundText}>Bound</Text>
        </View>
        <TouchableOpacity
          style={[styles.rowRemoveButton, removeDisabled && styles.buttonDisabled]}
          onPress={() => onRemove(device.device_id)}
          disabled={removeDisabled}
          activeOpacity={0.8}
        >
          {removing
            ? <ActivityIndicator size="small" color="#f87171" />
            : <Text style={styles.rowRemoveText}>Remove</Text>}
        </TouchableOpacity>
      </View>
    </View>
  );
}

function WatchSourceRow({
  source, garminStatus, removing, removeDisabled, error, onRemove,
}) {
  const isGarmin = source.kind === 'garmin_connect';
  const meta = METHOD_META[source.kind];
  const label = meta ? meta.label : source.kind;
  const icon = meta ? meta.icon : 'watch-variant';
  const garminConfigured = isGarmin && garminStatus && garminStatus.configured;
  return (
    <View style={styles.deviceRow}>
      <View style={styles.deviceIcon}>
        <MaterialCommunityIcons name={icon} size={22} color="#818cf8" />
      </View>
      <View style={{ flex: 1 }}>
        <Text style={styles.deviceName}>{label}</Text>
        <Text style={styles.deviceMeta}>
          {source.device_id}
          {garminConfigured && (
            <>
              {' · '}
              <Text style={{ color: garminFetchStatusColor(garminStatus.last_fetch_status) }}>
                {formatGarminFetchStatus(garminStatus.last_fetch_status)}
              </Text>
            </>
          )}
        </Text>
        {!!error && (
          <View style={styles.rowError}>
            <MaterialCommunityIcons name="alert-circle-outline" size={12} color="#f87171" />
            <Text style={styles.rowErrorText}>{error}</Text>
          </View>
        )}
      </View>
      <TouchableOpacity
        style={[styles.rowRemoveButton, removeDisabled && styles.buttonDisabled]}
        onPress={() => onRemove(source.device_id)}
        disabled={removeDisabled}
        activeOpacity={0.8}
      >
        {removing
          ? <ActivityIndicator size="small" color="#f87171" />
          : <Text style={styles.rowRemoveText}>Remove</Text>}
      </TouchableOpacity>
    </View>
  );
}

export default function DeviceScreen() {
  const [devices, setDevices]     = useState([]);
  const [watches, setWatches]     = useState([]);
  const [devicesLoaded, setDevicesLoaded] = useState(false);
  const [loading, setLoading]     = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError]         = useState('');
  const [notice, setNotice]       = useState('');
  const [removingId, setRemovingId] = useState('');
  const [removeErrors, setRemoveErrors] = useState({});

  const [deviceId, setDeviceId]       = useState('');
  const [displayName, setDisplayName] = useState('');
  const [pairCode, setPairCode]       = useState('');
  const [ciqCode, setCiqCode]         = useState('');
  const [expandedMethod, setExpandedMethod] = useState('');
  const [linkedDoctor, setLinkedDoctor] = useState(null);
  const [formBusy, setFormBusy]       = useState(''); // 'bind' | 'link' | 'unlink' | 'ciq' | ''

  const [garminStatus, setGarminStatus] = useState(null);
  const [garminLoading, setGarminLoading] = useState(true);
  const [garminBusy, setGarminBusy]   = useState(''); // 'save' | 'remove' | ''
  const [garminError, setGarminError] = useState('');
  const [garminNotice, setGarminNotice] = useState('');
  const [garminKey, setGarminKey]     = useState('');
  const [garminExpiry, setGarminExpiry] = useState('');

  async function load({ silent = false } = {}) {
    if (!silent) setError('');
    if (silent) setRefreshing(true); else setLoading(true);
    try {
      const { devices: list, watches: watchList } = await fetchDevices();
      setDevices(list);
      setWatches(watchList);
      setDevicesLoaded(true);
      setRemoveErrors({});
      setError('');
    } catch (err) {
      setError(err.message || 'Could not load your devices');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  async function loadGarminStatus({ silent = false } = {}) {
    if (!silent) setGarminLoading(true);
    try {
      const status = await fetchGarminStatus();
      setGarminStatus(status);
      setGarminError('');
    } catch (err) {
      setGarminError(err.message || 'Could not load Garmin key status');
    } finally {
      if (!silent) setGarminLoading(false);
    }
  }

  useFocusEffect(
    useCallback(() => {
      load();
      loadGarminStatus();
      // Cache paints instantly; /auth/my-doctor then refreshes the name — a
      // successful read with no doctor is authoritative and clears the cache,
      // while request failures keep it so the card survives offline.
      AsyncStorage.getItem(LINKED_DOCTOR_KEY)
        .then(raw => raw && setLinkedDoctor(JSON.parse(raw)))
        .catch(() => {})
        .then(() => getMyDoctor())
        .then(body => {
          if (body && body.doctor) {
            setLinkedDoctor(body.doctor);
            return AsyncStorage.setItem(LINKED_DOCTOR_KEY, JSON.stringify(body.doctor));
          }
          setLinkedDoctor(null);
          return AsyncStorage.removeItem(LINKED_DOCTOR_KEY);
        })
        .catch(() => {});
      return () => {};
    }, [])
  );

  async function handleBind() {
    setError('');
    setNotice('');
    if (!deviceId.trim()) {
      setError('Enter a device ID from the watch');
      return;
    }
    setFormBusy('bind');
    try {
      await bindDevice(deviceId.trim(), displayName);
      setDeviceId('');
      setDisplayName('');
      setNotice('Watch connected');
      await load({ silent: true });
    } catch (err) {
      // 409 etc. come verbatim from the API ("Device is already bound to another patient").
      setError(err.message || 'Could not bind device');
    } finally {
      setFormBusy('');
    }
  }

  async function handlePairCiq() {
    setError('');
    setNotice('');
    const code = ciqCode.trim();
    if (!code) {
      setError('Enter the pairing code shown on the watch');
      return;
    }
    setFormBusy('ciq');
    try {
      await confirmCiqPairing(code);
      setCiqCode('');
      setNotice('Watch paired — waiting for the watch to claim');
      await load({ silent: true });
    } catch (err) {
      // 404/409/410/429 surface verbatim.
      setError(err.message || 'Could not pair watch');
    } finally {
      setFormBusy('');
    }
  }

  async function handleLink() {
    setError('');
    setNotice('');
    if (pairCode.trim().length < 4) {
      setError('Enter the pairing code from your doctor');
      return;
    }
    setFormBusy('link');
    try {
      const result = await linkDoctor(pairCode.trim());
      if (result && result.doctor) {
        setLinkedDoctor(result.doctor);
        await AsyncStorage.setItem(LINKED_DOCTOR_KEY, JSON.stringify(result.doctor));
      }
      setPairCode('');
      setNotice('Linked to your doctor');
    } catch (err) {
      // 404 "Unknown pairing code" etc. surface verbatim.
      setError(err.message || 'Could not link to doctor');
    } finally {
      setFormBusy('');
    }
  }

  async function handleUnlinkDoctor() {
    setError('');
    setNotice('');
    setFormBusy('unlink');
    try {
      await unlinkDoctor();
      setLinkedDoctor(null);
      await AsyncStorage.removeItem(LINKED_DOCTOR_KEY);
      setPairCode('');
      setNotice('Doctor link removed');
    } catch (err) {
      setError(err.message || 'Could not remove doctor link');
    } finally {
      setFormBusy('');
    }
  }

  async function handleSaveGarmin() {
    setGarminError('');
    setGarminNotice('');
    const key = garminKey.trim();
    if (!key) {
      setGarminError('Enter your Garmin Personal API key');
      return;
    }
    const expiry = garminExpiry.trim();
    if (expiry && !/^\d{4}-\d{2}-\d{2}$/.test(expiry)) {
      setGarminError('Expiry date must be YYYY-MM-DD');
      return;
    }
    setGarminBusy('save');
    try {
      await saveGarminKey(key, expiry || undefined);
      setGarminKey('');
      setGarminExpiry('');
      setGarminNotice('Garmin key saved');
      // Reload so the watch card picks up the newly attached Garmin source.
      await load({ silent: true });
      await loadGarminStatus({ silent: true });
    } catch (err) {
      // 503 unconfigured storage, 422 validation and 403 role errors surface verbatim.
      setGarminError(err.message || 'Could not save Garmin key');
    } finally {
      setGarminBusy('');
    }
  }

  async function handleRemoveGarmin() {
    setGarminError('');
    setGarminNotice('');
    setGarminBusy('remove');
    try {
      await deleteGarminKey();
      setGarminKey('');
      setGarminExpiry('');
      setGarminNotice('Garmin key removed');
      await loadGarminStatus({ silent: true });
      await load({ silent: true });
    } catch (err) {
      setGarminError(err.message || 'Could not remove Garmin key');
    } finally {
      setGarminBusy('');
    }
  }

  async function handleRemoveDevice(id) {
    setError('');
    setNotice('');
    setRemoveErrors(prev => {
      if (!prev[id]) return prev;
      const next = { ...prev };
      delete next[id];
      return next;
    });
    setRemovingId(id);
    try {
      const result = await deleteDevice(id);
      setNotice(
        result && result.garmin_key_cleared
          ? 'Watch removed; Garmin key cleared'
          : 'Watch removed'
      );
      setGarminError('');
      setGarminNotice('');
      await load({ silent: true });
      await loadGarminStatus({ silent: true });
    } catch (err) {
      setRemoveErrors(prev => ({ ...prev, [id]: err.message || 'Could not remove device' }));
    } finally {
      setRemovingId('');
    }
  }

  if (loading) {
    return (
      <View style={[styles.root, styles.center]}>
        <ActivityIndicator size="large" color="#818cf8" />
      </View>
    );
  }

  // Server truth drives the add card; a flat-only legacy response (watches
  // absent/empty) keeps the old behaviour and shows no add area when devices exist.
  const hasWatches = watches.length > 0;
  const watchDeviceIds = new Set();
  const attachedKinds = new Set();
  watches.forEach(w => (w.sources || []).forEach(s => {
    watchDeviceIds.add(s.device_id);
    attachedKinds.add(s.kind);
  }));
  const missing = METHODS.filter(k => !attachedKinds.has(k));
  const otherDevices = hasWatches
    ? devices.filter(d => !watchDeviceIds.has(d.device_id))
    : devices;
  const showAddCard = devicesLoaded && (hasWatches ? missing.length > 0 : devices.length === 0);
  const allAttached = hasWatches && missing.length === 0;
  // Auto-expand a sole missing method; otherwise collapse until tapped.
  const activeMethod = expandedMethod && missing.includes(expandedMethod)
    ? expandedMethod
    : (missing.length === 1 ? missing[0] : '');

  return (
    <ScrollView
      style={styles.root}
      contentContainerStyle={styles.scroll}
      showsVerticalScrollIndicator={false}
      refreshControl={
        <RefreshControl
          refreshing={refreshing}
          onRefresh={() => {
            load({ silent: true });
            loadGarminStatus({ silent: true });
          }}
          tintColor="#818cf8"
          colors={['#818cf8']}
        />
      }
    >
      {/* Error / notice banners */}
      {!!error && (
        <View style={styles.banner}>
          <MaterialCommunityIcons name="alert-circle-outline" size={16} color="#f87171" />
          <Text style={[styles.bannerText, { color: '#f87171' }]}>{error}</Text>
        </View>
      )}
      {!!notice && (
        <View style={styles.banner}>
          <MaterialCommunityIcons name="check-circle-outline" size={16} color="#4ade80" />
          <Text style={[styles.bannerText, { color: '#4ade80' }]}>{notice}</Text>
        </View>
      )}

      {/* ── Linked doctor ── */}
      <View style={styles.card}>
        <Text style={styles.cardTitle}>My Doctor</Text>
        {linkedDoctor ? (
          <View style={styles.linkedRow}>
            <MaterialCommunityIcons name="stethoscope" size={22} color="#4ade80" />
            <View style={{ flex: 1 }}>
              <Text style={styles.deviceName}>{linkedDoctor.name}</Text>
              <Text style={styles.deviceMeta}>{linkedDoctor.email}</Text>
            </View>
            <View style={styles.deviceActions}>
              <View style={[styles.boundBadge, { backgroundColor: '#0a2010', borderColor: '#14532d' }]}>
                <Text style={[styles.boundText, { color: '#4ade80' }]}>Linked</Text>
              </View>
              <TouchableOpacity
                style={[styles.rowRemoveButton, formBusy === 'unlink' && styles.buttonDisabled]}
                onPress={handleUnlinkDoctor}
                disabled={formBusy !== ''}
                activeOpacity={0.8}
              >
                {formBusy === 'unlink'
                  ? <ActivityIndicator size="small" color="#f87171" />
                  : <Text style={styles.rowRemoveText}>Remove</Text>}
              </TouchableOpacity>
            </View>
          </View>
        ) : (
          <>
            <Text style={styles.cardHint}>
              Not linked yet — enter the 12-character code your doctor shares with you.
            </Text>
            <View style={styles.inputGroup}>
              <Text style={styles.label}>Pairing code</Text>
              <View style={styles.inputWrap}>
                <MaterialCommunityIcons name="key-outline" size={18} color="#555" style={styles.inputIcon} />
                <TextInput
                  style={styles.input}
                  placeholder="e.g. AB12CD34EF56"
                  placeholderTextColor="#444"
                  autoCapitalize="characters"
                  autoCorrect={false}
                  value={pairCode}
                  onChangeText={setPairCode}
                />
              </View>
            </View>
            <TouchableOpacity
              style={[styles.button, formBusy === 'link' && styles.buttonDisabled]}
              onPress={handleLink}
              disabled={formBusy !== ''}
              activeOpacity={0.8}
            >
              {formBusy === 'link'
                ? <ActivityIndicator color="#fff" size="small" />
                : <Text style={styles.buttonText}>Link to Doctor</Text>}
            </TouchableOpacity>
          </>
        )}
      </View>

      {/* ── Unified watch cards, else legacy flat device list ── */}
      {hasWatches ? (
        <>
          {watches.map(watch => (
            <View key={watch.watch_id} style={styles.card}>
              <Text style={styles.cardTitle}>{watch.display_name || 'My watch'}</Text>
              {(watch.sources || []).length === 0 ? (
                <Text style={styles.cardHint}>No sources attached to this watch.</Text>
              ) : (
                watch.sources.map(source => (
                  <WatchSourceRow
                    key={`${watch.watch_id}-${source.kind}`}
                    source={source}
                    garminStatus={garminStatus}
                    removing={removingId === source.device_id}
                    removeDisabled={removingId !== ''}
                    error={removeErrors[source.device_id]}
                    onRemove={handleRemoveDevice}
                  />
                ))
              )}
            </View>
          ))}
          {otherDevices.length > 0 && (
            <View style={styles.card}>
              <Text style={styles.cardTitle}>Other devices</Text>
              {otherDevices.map(d => (
                <DeviceRow
                  key={d.device_id}
                  device={d}
                  removing={removingId === d.device_id}
                  removeDisabled={removingId !== ''}
                  error={removeErrors[d.device_id]}
                  onRemove={handleRemoveDevice}
                />
              ))}
            </View>
          )}
        </>
      ) : (
        <View style={styles.card}>
          <Text style={styles.cardTitle}>My Devices</Text>
          {devices.length === 0 ? (
            <View style={styles.emptyWrap}>
              <MaterialCommunityIcons
                name={devicesLoaded ? 'watch-off' : 'alert-circle-outline'}
                size={30}
                color="#333"
              />
              <Text style={styles.emptyText}>
                {devicesLoaded ? 'No watch connected' : 'Devices unavailable'}
              </Text>
              <Text style={styles.emptyHint}>
                {devicesLoaded
                  ? 'Connect a watch using one of the options below.'
                  : 'Pull to refresh to try loading your devices again.'}
              </Text>
            </View>
          ) : (
            devices.map(d => (
              <DeviceRow
                key={d.device_id}
                device={d}
                removing={removingId === d.device_id}
                removeDisabled={removingId !== ''}
                error={removeErrors[d.device_id]}
                onRemove={handleRemoveDevice}
              />
            ))
          )}
        </View>
      )}

      {allAttached && (
        <Text style={styles.allAttachedHint}>
          All connection methods added — remove a source to change it
        </Text>
      )}

      {showAddCard && (
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Add a connection</Text>
          {missing.map(method => {
            const meta = METHOD_META[method];
            const expanded = activeMethod === method;
            return (
              <View key={method} style={styles.methodWrap}>
                <TouchableOpacity
                  style={[styles.methodRow, expanded && styles.methodRowExpanded]}
                  onPress={() => setExpandedMethod(prev => (prev === method ? '' : method))}
                  activeOpacity={0.8}
                >
                  <View style={styles.deviceIcon}>
                    <MaterialCommunityIcons name={meta.icon} size={22} color="#818cf8" />
                  </View>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.deviceName}>{meta.label}</Text>
                    <Text style={styles.methodDescription}>{meta.description}</Text>
                  </View>
                  <MaterialCommunityIcons
                    name={expanded ? 'chevron-up' : 'chevron-down'}
                    size={20}
                    color="#555"
                  />
                </TouchableOpacity>
                {expanded && (
                  <View style={styles.methodForm}>
                    {method === 'garmin_connect' && (
                      <>
                        <Text style={styles.cardHint}>
                          Connect your real Garmin watch using your own Garmin Personal API key —
                          the watch is added to My Devices automatically. Recorded overnight data
                          only; for personal, non-commercial use.
                        </Text>

                        <View style={styles.garminStatusBox}>
                          <View style={styles.garminStatusHeader}>
                            <Text style={styles.garminStatusTitle}>Status</Text>
                            {garminLoading ? (
                              <ActivityIndicator size="small" color="#818cf8" />
                            ) : garminStatus ? (
                              <View style={[styles.boundBadge, garminStatus.configured && styles.configuredBadge]}>
                                <Text style={[styles.boundText, garminStatus.configured && styles.configuredText]}>
                                  {garminStatus.configured ? 'Configured' : 'Not configured'}
                                </Text>
                              </View>
                            ) : (
                              <Text style={styles.garminUnavailable}>Unavailable</Text>
                            )}
                          </View>

                          {garminStatus && garminStatus.configured && (
                            <>
                              <View style={styles.garminMetaRow}>
                                <Text style={styles.garminMetaLabel}>Saved key</Text>
                                <Text style={styles.garminMetaValue}>•••• {garminStatus.key_last4 || '----'}</Text>
                              </View>
                              {!!garminStatus.expires_on && (
                                <View style={styles.garminMetaRow}>
                                  <Text style={styles.garminMetaLabel}>Expires</Text>
                                  <Text style={styles.garminMetaValue}>{garminStatus.expires_on}</Text>
                                </View>
                              )}
                              <View style={styles.garminMetaRow}>
                                <Text style={styles.garminMetaLabel}>Last fetch night</Text>
                                <Text style={styles.garminMetaValue}>{garminStatus.last_fetch_night || '—'}</Text>
                              </View>
                              <View style={styles.garminMetaRow}>
                                <Text style={styles.garminMetaLabel}>Last fetch status</Text>
                                <Text
                                  style={[
                                    styles.garminMetaValue,
                                    { color: garminFetchStatusColor(garminStatus.last_fetch_status) },
                                  ]}
                                >
                                  {formatGarminFetchStatus(garminStatus.last_fetch_status)}
                                </Text>
                              </View>
                            </>
                          )}
                          {garminStatus && !garminStatus.configured && (
                            <Text style={styles.garminEmptyText}>
                              No Garmin key saved. Save your Personal API key below to include recorded overnight Garmin data.
                            </Text>
                          )}
                        </View>

                        {!!garminError && (
                          <View style={styles.garminMessage}>
                            <MaterialCommunityIcons name="alert-circle-outline" size={14} color="#f87171" />
                            <Text style={[styles.garminMessageText, { color: '#f87171' }]}>{garminError}</Text>
                          </View>
                        )}
                        {!!garminNotice && (
                          <View style={styles.garminMessage}>
                            <MaterialCommunityIcons name="check-circle-outline" size={14} color="#4ade80" />
                            <Text style={[styles.garminMessageText, { color: '#4ade80' }]}>{garminNotice}</Text>
                          </View>
                        )}

                        <View style={styles.inputGroup}>
                          <Text style={styles.label}>Garmin API key</Text>
                          <View style={styles.inputWrap}>
                            <MaterialCommunityIcons name="key-outline" size={18} color="#555" style={styles.inputIcon} />
                            <TextInput
                              style={styles.input}
                              placeholder="Paste your Personal API key"
                              placeholderTextColor="#444"
                              secureTextEntry
                              autoCapitalize="none"
                              autoCorrect={false}
                              value={garminKey}
                              onChangeText={setGarminKey}
                              editable={garminBusy === ''}
                            />
                          </View>
                        </View>
                        <View style={styles.inputGroup}>
                          <Text style={styles.label}>Key expiry (optional)</Text>
                          <View style={styles.inputWrap}>
                            <MaterialCommunityIcons name="calendar-outline" size={18} color="#555" style={styles.inputIcon} />
                            <TextInput
                              style={styles.input}
                              placeholder="YYYY-MM-DD"
                              placeholderTextColor="#444"
                              autoCapitalize="none"
                              autoCorrect={false}
                              value={garminExpiry}
                              onChangeText={setGarminExpiry}
                              editable={garminBusy === ''}
                            />
                          </View>
                        </View>

                        <View style={styles.garminActions}>
                          <TouchableOpacity
                            style={[styles.button, styles.garminAction, garminBusy !== '' && styles.buttonDisabled]}
                            onPress={handleSaveGarmin}
                            disabled={garminBusy !== ''}
                            activeOpacity={0.8}
                          >
                            {garminBusy === 'save'
                              ? <ActivityIndicator color="#fff" size="small" />
                              : <Text style={styles.buttonText}>Save Key</Text>}
                          </TouchableOpacity>
                          <TouchableOpacity
                            style={[
                              styles.removeButton,
                              styles.garminAction,
                              (garminBusy !== '' || !(garminStatus && garminStatus.configured)) && styles.buttonDisabled,
                            ]}
                            onPress={handleRemoveGarmin}
                            disabled={garminBusy !== '' || !(garminStatus && garminStatus.configured)}
                            activeOpacity={0.8}
                          >
                            {garminBusy === 'remove'
                              ? <ActivityIndicator color="#f87171" size="small" />
                              : <Text style={styles.removeButtonText}>Remove</Text>}
                          </TouchableOpacity>
                        </View>
                      </>
                    )}

                    {method === 'connect_iq' && (
                      <>
                        <Text style={styles.cardHint}>
                          Open Sleep Collector on the watch and enter the code shown on its screen.
                        </Text>
                        <View style={styles.inputGroup}>
                          <Text style={styles.label}>Pairing code</Text>
                          <View style={styles.inputWrap}>
                            <MaterialCommunityIcons name="key-outline" size={18} color="#555" style={styles.inputIcon} />
                            <TextInput
                              style={styles.input}
                              placeholder="XXXX-XXXX"
                              placeholderTextColor="#444"
                              autoCapitalize="characters"
                              autoCorrect={false}
                              value={ciqCode}
                              onChangeText={setCiqCode}
                              editable={formBusy === ''}
                            />
                          </View>
                        </View>
                        <TouchableOpacity
                          style={[styles.button, formBusy === 'ciq' && styles.buttonDisabled]}
                          onPress={handlePairCiq}
                          disabled={formBusy !== ''}
                          activeOpacity={0.8}
                        >
                          {formBusy === 'ciq'
                            ? <ActivityIndicator color="#fff" size="small" />
                            : <Text style={styles.buttonText}>Pair watch</Text>}
                        </TouchableOpacity>
                      </>
                    )}

                    {method === 'demo_band' && (
                      <>
                        <Text style={styles.cardHint}>
                          Pairs a SleepMonitor demo band by its device ID. Re-connecting the same
                          ID updates its name.
                        </Text>
                        <View style={styles.inputGroup}>
                          <Text style={styles.label}>Device ID</Text>
                          <View style={styles.inputWrap}>
                            <MaterialCommunityIcons name="identifier" size={18} color="#555" style={styles.inputIcon} />
                            <TextInput
                              style={styles.input}
                              placeholder="e.g. watch-001"
                              placeholderTextColor="#444"
                              autoCapitalize="none"
                              autoCorrect={false}
                              value={deviceId}
                              onChangeText={setDeviceId}
                            />
                          </View>
                        </View>
                        <View style={styles.inputGroup}>
                          <Text style={styles.label}>Display name (optional)</Text>
                          <View style={styles.inputWrap}>
                            <MaterialCommunityIcons name="tag-outline" size={18} color="#555" style={styles.inputIcon} />
                            <TextInput
                              style={styles.input}
                              placeholder="e.g. Aqeel's watch"
                              placeholderTextColor="#444"
                              value={displayName}
                              onChangeText={setDisplayName}
                            />
                          </View>
                        </View>
                        <TouchableOpacity
                          style={[styles.button, formBusy === 'bind' && styles.buttonDisabled]}
                          onPress={handleBind}
                          disabled={formBusy !== ''}
                          activeOpacity={0.8}
                        >
                          {formBusy === 'bind'
                            ? <ActivityIndicator color="#fff" size="small" />
                            : <Text style={styles.buttonText}>Connect Watch</Text>}
                        </TouchableOpacity>
                      </>
                    )}
                  </View>
                )}
              </View>
            );
          })}
        </View>
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: '#0a0a0f',
  },
  center: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  scroll: {
    paddingHorizontal: 20,
    paddingTop: 16,
    paddingBottom: 32,
  },

  banner: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    backgroundColor: '#0f0f1a',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 12,
    marginBottom: 12,
  },
  bannerText: {
    flex: 1,
    fontSize: 13,
    lineHeight: 18,
  },

  card: {
    backgroundColor: '#0f0f1a',
    borderRadius: 16,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 16,
    marginBottom: 14,
  },
  cardTitle: {
    fontSize: 16,
    fontWeight: '600',
    color: '#e2e8f0',
    marginBottom: 12,
  },
  cardHint: {
    fontSize: 12,
    color: '#666',
    lineHeight: 18,
    marginBottom: 12,
  },

  methodWrap: {
    marginBottom: 10,
  },
  methodRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 12,
  },
  methodRowExpanded: {
    borderColor: '#2a2a4a',
  },
  methodDescription: {
    fontSize: 12,
    color: '#666',
    lineHeight: 16,
    marginTop: 2,
  },
  methodForm: {
    marginTop: 10,
  },
  allAttachedHint: {
    fontSize: 12,
    color: '#555',
    textAlign: 'center',
    marginBottom: 14,
    lineHeight: 18,
  },

  linkedRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 12,
    marginBottom: 12,
  },

  deviceRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 12,
    marginBottom: 10,
  },
  deviceIcon: {
    width: 40,
    height: 40,
    borderRadius: 12,
    backgroundColor: '#13132a',
    borderWidth: 1,
    borderColor: '#2a2a4a',
    alignItems: 'center',
    justifyContent: 'center',
  },
  deviceName: {
    fontSize: 14,
    fontWeight: '600',
    color: '#e2e8f0',
  },
  deviceMeta: {
    fontSize: 12,
    color: '#555',
    marginTop: 2,
  },
  boundBadge: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: '#2a2a4a',
    backgroundColor: '#13131f',
  },
  boundText: {
    fontSize: 11,
    fontWeight: '600',
    color: '#9ca3af',
    letterSpacing: 0.3,
  },
  deviceActions: {
    alignItems: 'flex-end',
    gap: 8,
  },
  rowRemoveButton: {
    minWidth: 64,
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#7f1d1d',
    backgroundColor: '#0a0a0f',
    alignItems: 'center',
    justifyContent: 'center',
  },
  rowRemoveText: {
    color: '#f87171',
    fontSize: 12,
    fontWeight: '600',
  },
  rowError: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    marginTop: 4,
  },
  rowErrorText: {
    flex: 1,
    color: '#f87171',
    fontSize: 11,
    lineHeight: 15,
  },

  emptyWrap: {
    alignItems: 'center',
    paddingVertical: 18,
    gap: 6,
  },
  emptyText: {
    fontSize: 14,
    color: '#888',
    fontWeight: '500',
  },
  emptyHint: {
    fontSize: 12,
    color: '#555',
    textAlign: 'center',
  },

  inputGroup: {
    marginBottom: 14,
  },
  label: {
    fontSize: 12,
    color: '#888',
    marginBottom: 8,
    letterSpacing: 0.5,
    textTransform: 'uppercase',
  },
  inputWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    paddingHorizontal: 12,
    height: 48,
  },
  inputIcon: {
    marginRight: 8,
  },
  input: {
    flex: 1,
    color: '#e2e8f0',
    fontSize: 15,
  },

  button: {
    backgroundColor: '#818cf8',
    borderRadius: 12,
    height: 48,
    alignItems: 'center',
    justifyContent: 'center',
  },
  buttonDisabled: {
    opacity: 0.6,
  },
  buttonText: {
    color: '#fff',
    fontSize: 15,
    fontWeight: '600',
    letterSpacing: 0.3,
  },

  garminStatusBox: {
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#1a1a2e',
    padding: 12,
    marginBottom: 14,
  },
  garminStatusHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 4,
  },
  garminStatusTitle: {
    fontSize: 12,
    color: '#888',
    letterSpacing: 0.5,
    textTransform: 'uppercase',
  },
  configuredBadge: {
    backgroundColor: '#0a2010',
    borderColor: '#14532d',
  },
  configuredText: {
    color: '#4ade80',
  },
  garminUnavailable: {
    fontSize: 12,
    color: '#9ca3af',
  },
  garminMetaRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
    marginTop: 6,
  },
  garminMetaLabel: {
    fontSize: 12,
    color: '#666',
  },
  garminMetaValue: {
    flexShrink: 1,
    fontSize: 12,
    fontWeight: '500',
    color: '#e2e8f0',
    textAlign: 'right',
  },
  garminEmptyText: {
    fontSize: 12,
    color: '#666',
    lineHeight: 18,
    marginTop: 4,
  },
  garminMessage: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    marginBottom: 12,
  },
  garminMessageText: {
    flex: 1,
    fontSize: 12,
    lineHeight: 18,
  },
  garminActions: {
    flexDirection: 'row',
    gap: 10,
  },
  garminAction: {
    flex: 1,
  },
  removeButton: {
    backgroundColor: '#0a0a0f',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#7f1d1d',
    height: 48,
    alignItems: 'center',
    justifyContent: 'center',
  },
  removeButtonText: {
    color: '#f87171',
    fontSize: 15,
    fontWeight: '600',
    letterSpacing: 0.3,
  },
});
