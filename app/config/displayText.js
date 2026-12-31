// displayText.js — every user-facing string, in one place. Edit only the quoted
// values; NEVER rename the keys — they are internal identifiers (payload fields,
// MQTT tier names, storage keys) that the app's logic depends on.

// Keys come from the trained model payload on patient/<uuid>/recommendation — do not rename.
export const AI_BAND_LABELS = {
  healthy:    'No concerning sleep pattern detected',
  monitor:    'Possible sleep pattern to monitor',
  see_doctor: 'Concerning sleep pattern — consult a clinician',
};

export const AI_BAND_DESCRIPTIONS = {
  healthy:    'Tonight’s feature values sit inside the typical healthy band.',
  monitor:    'Some of tonight’s feature values sit outside the typical healthy band.',
  see_doctor: 'Several of tonight’s feature values sit well outside the healthy band.',
};

// Keys match the MQTT payload tier names and code logic — do not rename.
// LONG → banner status cards; SHORT → event badges, pills, counts, legends.
export const TIER_LONG_LABELS = {
  Critical:   'Critical',
  Important:  'Moderate',
  Normal:     'Low Priority',
  Background: 'Background',
};

export const TIER_SHORT_LABELS = {
  Critical:   'Critical',
  Important:  'Moderate',
  Normal:     'Low Priority',
  Background: 'Background',
};

export const OFFLINE_TIER_LABEL = 'Offline — no live session';

// Keys are canonical tier leaf topics — do not rename; values are only what the UI
// shows. Namespaced `patient/<uuid>/sleep/<tier>` payload topics map to the leaf.
export const TOPIC_DISPLAY_LABELS = {
  'sleep/critical':   'sleep/urgent',
  'sleep/important':  'sleep/moderate',
  'sleep/normal':     'sleep/low-priority',
  'sleep/background': 'sleep/background',
};

const NAMESPACED_SLEEP_TOPIC_RE = /^patient\/[^/]+\/(sleep\/(?:critical|important|normal|background))$/;

function canonicalTopicKey(topic) {
  if (typeof topic !== 'string' || topic.length === 0) return null;
  const match = NAMESPACED_SLEEP_TOPIC_RE.exec(topic);
  return match ? match[1] : topic;
}

export function topicDisplayLabel(topic) {
  if (typeof topic !== 'string' || topic.length === 0) return '—';
  const key = canonicalTopicKey(topic);
  return Object.hasOwn(TOPIC_DISPLAY_LABELS, key)
    ? TOPIC_DISPLAY_LABELS[key]
    : topic;
}

// EventLog cards: what the user reads instead of a topic string. Keys are the
// canonical leaf topics; values are patient-facing (no topics, no QoS numbers).
// Kept separate from TOPIC_DISPLAY_LABELS, which the diagnostics screens still
// use to show topic-shaped names.
export const TOPIC_EVENT_LABELS = {
  'sleep/critical':   'Critical alert',
  'sleep/important':  'Important alert',
  'sleep/normal':     'Low-priority alert',
  'sleep/background': 'Background update',
};

export function topicEventLabel(topic) {
  if (typeof topic !== 'string' || topic.length === 0) return '—';
  const key = canonicalTopicKey(topic);
  return Object.hasOwn(TOPIC_EVENT_LABELS, key)
    ? TOPIC_EVENT_LABELS[key]
    : topic;
}

// Keys are screen rows (qos2 / qos1 / qos0) — the QoS numbers themselves stay.
export const QOS_LEVEL_TEXT = {
  qos2: {
    useCase: 'Urgent readings — reserved for high-priority alerts',
    explain: 'Exactly-once delivery. The broker stores the message and waits for acknowledgement. Used for the highest-priority readings.',
  },
  qos1: {
    useCase: 'Watch readings — moderate-priority trends',
    explain: 'At least once delivery. Messages may duplicate but are never lost. Used for moderate-priority trends.',
  },
  qos0: {
    useCase: 'Routine readings + background statistics',
    explain: 'Best-effort delivery. May be dropped under network load. Acceptable for routine readings and statistics.',
  },
};

// Day-scoped Home strip (GET /readings/day); per-tier labels reuse tierShortLabel.
export const DAY_TEXT = {
  title: 'Today',
  empty: 'No readings yet today',
  readingsUnit: 'readings',
  spo2Label: 'SpO2',
  hrLabel: 'Heart rate',
  hrvLabel: 'HRV',
  spo2Unit: '%',
  hrUnit: 'bpm',
  hrvUnit: 'ms',
  rangeSeparator: ' / ',
  emptyValue: '—',
};

export const DISCLAIMER = {
  footer:
    '⚠️ Research prototype — not a medical device. Guidance only; consult a clinician for medical concerns.',

  inlineNote:
    'This indicator is a proposed sleep-related guidance tier derived from clinical sleep-study data. It is not a diagnosis and has not been validated on your Garmin device.',

  limitedDataNote:
    'Limited recorded data — this guidance band is a best-effort estimate from a sparse night; treat it with extra caution.',

  awaiting: 'Awaiting nightly analysis.',

  // "{{bands}}" is replaced with AI_BAND_LABELS values at render time so bullets match the tiers.
  about: {
    title: 'About this feature',
    intro:
      'This sleep guidance feature is a research prototype and is not a medical device, diagnostic tool, or clinical decision support system.',
    bullets: [
      'The indicators ({{bands}}) are proposed sleep-related guidance tiers, not medical diagnoses.',
      'They are derived from the PAAWS Sleep Protocol dataset (clinical polysomnography), not from your Garmin watch data directly.',
      'Any mapping from sleep-study metrics (e.g., AHI) to these tiers is a research proposal and requires review by a medical professional before clinical use.',
      'Scores shown are model outputs and are not calibrated clinical probabilities unless stated otherwise.',
      'The model has not been validated on wrist-worn Garmin sensors; results may differ from clinical sleep studies.',
    ],
    closing:
      'Do not use this feature for diagnosis, treatment decisions, triage, or any safety-critical purpose. If you have concerns about your sleep or health, consult a qualified healthcare professional.',
  },

  ackTitle:      'Research prototype',
  ackHint:       'Please read and confirm before continuing.',
  acknowledgement:
    'I understand this feature is a research prototype, is not a medical device or diagnosis, and that I should consult a qualified healthcare professional for any medical concern.',
  agreeLabel: 'I agree',
};

// AsyncStorage key for the first-launch acknowledgement — changing it silently resets the acknowledgement on every device.
export const ACK_STORAGE_KEY = 'disclaimer_ack_v1';

// Profile screen (patient + doctor navigators): identity card and inline name edit.
export const PROFILE = {
  tabTitle:       'Profile',
  sectionAccount: 'Account',
  sectionAppInfo: 'App info',
  roleLabels:     { doctor: 'Doctor', patient: 'Patient' },
  save:           'Save',
  cancel:         'Cancel',
  logout:         'Logout',
  errEmptyName:   'Enter a name first.',
  errUnauth:      'Your session has expired — sign in again.',
  errSaveFailed:  'Could not update your name.',
};

// Save is Android-only — iOS saves via the share sheet's native "Save to Files".
export const EXPORT_SHEET_TEXT = {
  title:  'Export report',
  cancel: 'Cancel',
  actions: {
    share: 'Share',
    save:  'Save to device',
  },
  saveToast: 'Report saved to your device',
  session: {
    title:       'Sleep report',
    subtitle:    'Today’s measured sleep data — tier counts, vitals, sessions and every stored reading',
    unavailable: 'No day data yet',
  },
  liveSession: {
    title:       'Live session report',
    subtitle:    'What’s streaming now — tier counts, delivery reliability, timeline',
    unavailable: 'No session recorded yet',
  },
  pattern: {
    title:       'Sleep pattern report (nightly)',
    subtitle:    'Guidance tier, model score, findings & disclaimers',
    limitedDataSubtitle: 'Limited data — sparse night; lower-confidence guidance tier',
    unavailable: 'Nightly analysis hasn’t run yet',
  },
};

// Sleep report PDF copy (patient day report + doctor live-session copy).
export const SLEEP_REPORT_TEXT = {
  title:          'Sleep Report',
  emptyReadings:  'No measured readings in this window.',
  sleepOnlyNote:  'Sleep (measured) data only — periodic statistics messages are excluded because they are not stored.',
  liveStatsNote:  'Counts are the publisher’s live session statistics and include periodic statistics messages.',
  truncationNote: (shown, total) => `Showing the first ${shown} of ${total} measured readings.`,
  liveTruncationNote: (shown, total) => `Showing the last ${shown} of ${total} session readings.`,
  sessionsHeading: 'Sessions contributing',
  readingsHeading: 'Measured readings',
  qosHeading:     'QoS transmission summary',
};

// Every string the nightly PDF shows; the finding templates receive numbers from the trained-model payload.
export const APP_VERSION = '0.2.0'; // stamped on reports — keep in sync with app.json version and package.json
export const PATTERN_REPORT_TEXT = {
  title:            'Sleep Pattern Report',
  researchTag:      'Research Prototype',
  experimentalNote: 'Generated by an experimental feature — not a clinical report.',

  limitedDataNotice:
    'Limited recorded data — this guidance band was computed from limited, sparse readings and is lower-confidence than a full-night analysis.',
  deviceModel:      'device model not recorded',
  dataSourceFallback: 'Garmin recording window — start/end not available',
  na:               'Not available',

  scoreLabel:  'Model score (uncalibrated)',
  scoreNote:   'Uncalibrated model output on a 0–1 scale — not a probability of any disease.',
  thresholdFlagged: 'Score crossed the model’s review threshold — flagged for follow-up tonight.',
  thresholdClean:   'Below the model’s review threshold for an elevated pattern.',

  // "Title times not derivable" lines for metrics this sensor cannot measure.
  noSleepStaging: 'Not derivable — this sensor does not distinguish sleep stages.',
  noBreathing:    'Not measured by this sensor (no airflow / effort channel).',
  hrvTooShort:    'Too few HRV epochs for a reliable nightly value.',

  findingsNote: 'Derived from tonight’s feature values only — indicative observations, not clinical interpretations or feature importances. These are associations, not causes.',
  findingsEmpty: 'No single feature stood out in tonight’s data.',

  // One finding line per nightly feature outside its research-plausible observation — never a direction of care.
  findings: {
    desat:   pct => `SpO2 dipped below 90% in ${pct}% of tonight’s readings — more frequent dips are associated with the elevated bands in research testing.`,
    spo2Min: min => `SpO2 reached ${min}% at its lowest — below the 90% threshold the model uses as a desaturation reference.`,
    rmssd:   ms  => `Overnight HRV sat on the lower side (RMSSD median ${ms} ms) — lower HRV is associated with disrupted sleep in research settings.`,
  },

  nextSteps: {
    healthy:    'No concerning sleep pattern in tonight’s data. Keep consistent sleep habits and stable bed/wake times. If you have sleep symptoms or other medical concerns, discuss them with a healthcare professional.',
    monitor:    'Continue tracking your sleep pattern. Revisit in 2–4 weeks and consider lifestyle factors (caffeine, alcohol, late screens, irregular bed times).',
    see_doctor: 'Share this report with a qualified healthcare professional and discuss whether a clinical sleep study is appropriate.',
  },

  limitations: [
    'Trained on clinical sleep-study (polysomnography) data — PAAWS R2 v1.3 — and not validated on wrist-worn Garmin sensors.',
    'The score and tier are uncalibrated model outputs and may differ from clinical probabilities.',
    'Low-quality epochs and missing channels are excluded from the nightly features; per-channel coverage is shown in the sleep overview.',
    'The model’s review threshold was tuned for research recall, not as a clinical operating point.',
  ],

  sections: {
    data:        'Data source',
    hero:        'Summary indicator',
    overview:    'Sleep overview',
    findings:    'Pattern findings',
    nextSteps:   'Suggested next steps',
    limitations: 'Limitations & data quality',
    disclaimer:  'Disclaimer',
  },

  readDisclaimer: 'Read full disclaimer',

  // Reproducibility footer — omitted when the payload predates the newer fields.
  versionLine: ({ modelVersion, trainedOn } = {}) => {
    const parts = [`app v${APP_VERSION}`];
    if (modelVersion) parts.push(`model ${modelVersion}`);
    if (trainedOn)    parts.push(`trained on ${trainedOn}`);
    return parts.join(' · ');
  },
};

// A missing key falls back to the raw code identifier instead of crashing a screen.

export function aiBandLabel(band) {
  if (typeof band !== 'string' || band.length === 0) return '—';
  return Object.hasOwn(AI_BAND_LABELS, band) ? AI_BAND_LABELS[band] : band;
}

export function aiBandDescription(band) {
  if (typeof band !== 'string' || band.length === 0) return '';
  return Object.hasOwn(AI_BAND_DESCRIPTIONS, band) ? AI_BAND_DESCRIPTIONS[band] : '';
}

// Tier-driven next-step sentence; '' when the band is unknown (caller renders the PDF fallback).
export function patternNextStep(band) {
  if (typeof band !== 'string' || band.length === 0) return '';
  return Object.hasOwn(PATTERN_REPORT_TEXT.nextSteps, band)
    ? PATTERN_REPORT_TEXT.nextSteps[band]
    : '';
}

export function tierLongLabel(tier) {
  if (typeof tier !== 'string' || tier.length === 0) return '—';
  return Object.hasOwn(TIER_LONG_LABELS, tier) ? TIER_LONG_LABELS[tier] : tier;
}

export function tierShortLabel(tier) {
  if (typeof tier !== 'string' || tier.length === 0) return '—';
  return Object.hasOwn(TIER_SHORT_LABELS, tier) ? TIER_SHORT_LABELS[tier] : tier;
}

// "3 urgent · 1 watch" subtitle, built from the short labels so wording changes propagate.
export function alertSubtitleCounts(criticalCount, importantCount) {
  return `${criticalCount} ${tierShortLabel('Critical').toLowerCase()} `
       + `· ${importantCount} ${tierShortLabel('Important').toLowerCase()}`;
}

// Expands "{{bands}}" inside DISCLAIMER.about.bullets so About-screen wording follows AI_BAND_LABELS.
export function aboutBulletText(bullet) {
  if (typeof bullet !== 'string' || !bullet.includes('{{bands}}')) return bullet;
  return bullet.replaceAll(
    '{{bands}}',
    Object.values(AI_BAND_LABELS).map(label => `"${label}"`).join(', '),
  );
}
