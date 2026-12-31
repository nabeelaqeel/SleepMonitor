import Toybox.Application.Properties;
import Toybox.Application.Storage;
import Toybox.Communications;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;
import Toybox.Sensor;
import Toybox.SensorHistory;
import Toybox.System;
import Toybox.Time;
import Toybox.Timer;
import Toybox.WatchUi;

// Stage 1 collector: 1-min rows (hr/hrv from R-R, motion from accel, held SpO2),
// bounded pending queue, sequential HTTPS POST upload with retry. Adds the
// pairable-watch credentials/state machine (PAIR_REQUEST -> PAIR_WAIT ->
// COLLECTING) while keeping legacy .SET property provisioning working.
class CollectorView extends WatchUi.View {
    private const EPOCH_MS = 60000;
    private const EPOCH_SLACK_MS = 500;
    private const TICK_MS = 30000;
    private const RETRY_MS = 30000;
    private const MAX_RETRY_MS = 60000;
    private const MAX_PENDING = 120;
    private const NO_RR_HINT_MS = 30000;

    private const MODE_COLLECTING = 0;
    private const MODE_PAIR_REQUEST = 1;
    private const MODE_PAIR_WAIT = 2;
    private const PAIR_TICK_MS = 1000;
    private const PAIR_REQUEST_RETRY_MS = 30000;
    private const PAIR_POLL_MS = 5000;
    private const PAIR_RESTART_DELAY_MS = 3000;
    private const PAIR_ERR_MIN_MS = 10000;
    private const PAIR_ERR_MAX_MS = 30000;

    private const KEY_TOKEN = "ciq_token";
    private const KEY_DEVICE_ID = "ciq_device_id";
    private const KEY_ENDPOINT = "ciq_endpoint";
    private const KEY_SESSION_ENDPOINT = "ciq_session_endpoint";

    private var _startMs as Number;
    private var _sessionId as String;
    private var _epochStartMs as Number;

    private var _epochRR as Array<Number>;
    private var _accelDevSum as Float = 0.0;
    private var _accelCount as Number = 0;

    private var _beats as Number = 0;
    private var _rrOkLogged as Boolean = false;
    private var _accelOkLogged as Boolean = false;

    private var _spo2 as Float = 0.0;
    private var _hasSpo2 as Boolean = false;
    private var _spo2ErrLogged as Boolean = false;

    private var _nextSeq as Number = 1;
    private var _sent as Number = 0;
    private var _pending as Array<Dictionary>;
    private var _inFlight as Boolean = false;
    private var _inFlightKind as String = "row";
    private var _inFlightSeq as Number = 0;
    private var _inFlightEvent as String = "";
    private var _inFlightStartMs as Number = 0;
    private var _nextRetryMs as Number = 0;
    private var _backoffMs as Number = RETRY_MS;
    private var _hasCode as Boolean = false;
    private var _lastCode as Number = 0;

    private var _hasLastRow as Boolean = false;
    private var _lastHr as Float = 0.0;
    private var _lastHrv as Float = 0.0;
    private var _lastSpo2 as Float = 0.0;
    private var _lastMotion as Float = 0.0;

    private var _state as String = "READY";
    private var _mode as Number = MODE_COLLECTING;

    private var _token as String = "";
    private var _deviceId as String = "";
    private var _endpoint as String = "";
    private var _sessionEndpoint as String = "";
    private var _apiBase as String = "";

    private var _pairCode as String = "";
    private var _pairExpiresAtMs as Number = 0;
    private var _pairNextActionMs as Number = 0;
    private var _pairNextClaimMs as Number = 0;
    private var _pairClaimBackoffMs as Number = PAIR_ERR_MIN_MS;
    private var _pairState as String = "waiting...";

    private var _timer as Timer.Timer? = null;
    private var _timerPeriod as Number = 0;

    public function initialize() {
        WatchUi.View.initialize();
        _startMs = System.getTimer();
        _epochStartMs = _startMs;
        _sessionId = _newSessionId();
        _epochRR = [];
        _pending = [];
        _apiBase = _cleanBase(_readProperty("apiBase"));
        _loadCredentials();
        // Missing endpoint would leave rows stuck pending instead of pairing.
        if (
            _token.length() > 0 && _deviceId.length() > 0
            && _endpoint.length() > 0
        ) {
            _mode = MODE_COLLECTING;
            _state = "READY";
            _enqueueSessionStart();
        } else {
            _mode = MODE_PAIR_REQUEST;
            _pairState = "waiting...";
            _pairNextActionMs = _startMs;
            _pairClaimBackoffMs = PAIR_ERR_MIN_MS;
        }
    }

    public function onShow() as Void {
        if (_timer == null) {
            _timer = new Timer.Timer();
            _timerPeriod = _modeTimerPeriod();
            (_timer as Timer.Timer).start(method(:onTick), _timerPeriod, true);
        }
        if (_mode == MODE_COLLECTING && !_inFlight && _pending.size() > 0) {
            _pumpUpload();
        }
        WatchUi.requestUpdate();
    }

    public function onHide() as Void {
        var timer = _timer;
        if (timer != null) {
            (timer as Timer.Timer).stop();
            _timer = null;
        }
        _timerPeriod = 0;
    }

    public function onTick() as Void {
        var now = System.getTimer();
        if (_mode == MODE_COLLECTING) {
            if (now - _epochStartMs >= EPOCH_MS - EPOCH_SLACK_MS) {
                _finalizeEpoch(now);
                _epochStartMs = now;
                _epochRR = [];
                _accelDevSum = 0.0;
                _accelCount = 0;
            }
            if (!_inFlight && _pending.size() > 0 && now >= _nextRetryMs) {
                _pumpUpload();
            }
        } else {
            _pairTick(now);
        }
        WatchUi.requestUpdate();
    }

    public function handleSensorData(data as Sensor.SensorData) as Void {
        if (_mode != MODE_COLLECTING) {
            return;
        }
        if (data has :heartRateData) {
            var hrData = data.heartRateData;
            if (hrData != null) {
                var intervals = hrData.heartBeatIntervals;
                if (intervals != null) {
                    var n = intervals.size();
                    var added = 0;
                    for (var i = 0; i < n; i++) {
                        var rr = intervals[i];
                        if (rr != null && rr > 0) {
                            _beats += 1;
                            _epochRR.add(rr);
                            added += 1;
                        }
                    }
                    if (added > 0 && !_rrOkLogged) {
                        _rrOkLogged = true;
                        System.println(Lang.format("RROK t=$1$s n=$2$", [_elapsedSecStr(), added]));
                    }
                }
            }
        }

        if (data has :accelerometerData) {
            var acc = data.accelerometerData;
            if (acc != null) {
                var ax = acc.x;
                var ay = acc.y;
                var az = acc.z;
                var count = ax.size();
                if (ay.size() < count) {
                    count = ay.size();
                }
                if (az.size() < count) {
                    count = az.size();
                }
                for (var i = 0; i < count; i++) {
                    var xf = ax[i].toFloat();
                    var yf = ay[i].toFloat();
                    var zf = az[i].toFloat();
                    // x/y/z are milli-G; motion is mean | |a| - 1 g | in g.
                    var mag = Math.sqrt(xf * xf + yf * yf + zf * zf).toFloat() / 1000.0;
                    var dev = mag - 1.0;
                    if (dev < 0.0) {
                        dev = -dev;
                    }
                    _accelDevSum += dev;
                    _accelCount += 1;
                }
                if (count > 0 && !_accelOkLogged) {
                    _accelOkLogged = true;
                    System.println(Lang.format("ACCOK t=$1$s n=$2$", [_elapsedSecStr(), count]));
                }
            }
        }
    }

    private function _finalizeEpoch(now as Number) as Void {
        var n = _epochRR.size();
        var elapsedFloat = (now - _startMs).toFloat() / 1000.0;
        var elapsedStr = elapsedFloat.format("%.0f");
        var elapsedSec = (elapsedFloat + 0.5).toNumber();

        if (n < 2) {
            System.println(Lang.format("NODATA t=$1$s n=$2$", [elapsedStr, n]));
            return;
        }

        _refreshSpo2();
        if (!_hasSpo2) {
            _state = "WAITSPO2";
            System.println(Lang.format("WAITSPO2 t=$1$s", [elapsedStr]));
            return;
        }

        var sum = 0.0;
        var sumSq = 0.0;
        for (var i = 0; i < n; i++) {
            var rr = _epochRR[i].toFloat();
            sum += rr;
            if (i > 0) {
                var diff = (_epochRR[i] - _epochRR[i - 1]).toFloat();
                sumSq += diff * diff;
            }
        }
        var mean = sum / n.toFloat();
        var hr = 60000.0 / mean;
        var hrv = Math.sqrt(sumSq / (n - 1).toFloat()).toFloat();
        var motion = 0.0;
        if (_accelCount > 0) {
            motion = _accelDevSum / _accelCount.toFloat();
        }

        var seq = _nextSeq;
        _nextSeq += 1;

        var hrR = _round1(hr);
        var hrvR = _round1(hrv);
        var spo2R = _round1(_spo2);
        var moR = _round2(motion);
        var hrText = hrR.format("%.1f");
        var hrvText = hrvR.format("%.1f");
        var spo2Text = spo2R.format("%.1f");
        var moText = moR.format("%.2f");
        var token = _getToken();
        var deviceId = _getDeviceId();

        var params = {
            "sessionId" => _sessionId,
            "deviceId" => deviceId,
            "seq" => seq,
            "elapsedSec" => elapsedSec,
            "spo2" => spo2R,
            "hr" => hrR,
            "hrv" => hrvR,
            "motion" => moR,
            "event" => "unlabeled"
        } as Dictionary;
        if (token.length() > 0) {
            params["token"] = token;
        }

        _lastHr = hrR;
        _lastHrv = hrvR;
        _lastSpo2 = spo2R;
        _lastMotion = moR;
        _hasLastRow = true;
        _state = "READY";

        System.println(Lang.format("ROW t=$1$s seq=$2$ spo2=$3$s hr=$4$s hrv=$5$s mo=$6$s", [elapsedStr, seq, spo2Text, hrText, hrvText, moText]));

        _enqueue(seq, params);
        _pumpUpload();
    }

    private function _round1(v as Float) as Float {
        return (Math.round(v * 10.0) as Float) / 10.0;
    }

    private function _round2(v as Float) as Float {
        return (Math.round(v * 100.0) as Float) / 100.0;
    }

    private function _refreshSpo2() as Void {
        try {
            var options = {
                :period => new Time.Duration(86400),
                :order => SensorHistory.ORDER_NEWEST_FIRST
            };
            var iter = SensorHistory.getOxygenSaturationHistory(options);
            var sample = iter.next();
            while (sample != null) {
                var s = sample as SensorHistory.SensorSample;
                var d = s.data;
                if (d != null) {
                    if (d instanceof Float) {
                        _spo2 = (d as Float).toFloat();
                        _hasSpo2 = true;
                        break;
                    }
                    if (d instanceof Number) {
                        _spo2 = (d as Number).toFloat();
                        _hasSpo2 = true;
                        break;
                    }
                }
                sample = iter.next();
            }
        } catch (e) {
            if (!_spo2ErrLogged) {
                _spo2ErrLogged = true;
                System.println("SPO2ERR " + e.getErrorMessage());
            }
        }
    }

    private function _newSessionId() as String {
        return Lang.format("ciq-$1$-$2$-$3$", [Time.now().value(), System.getTimer(), Math.rand()]);
    }

    private function _enqueue(seq as Number, params as Dictionary) as Void {
        _enqueueItem({:kind => "row", :seq => seq, :event => "",
            :url => _getEndpoint(), :params => params});
    }

    private function _enqueueItem(item as Dictionary) as Void {
        if (_pending.size() >= MAX_PENDING) {
            var dropped = _pending[0] as Dictionary;
            var droppedKind = dropped[:kind] as String;
            if (droppedKind.equals("sess")) {
                System.println(Lang.format("DROP sess=$1$", [dropped[:event] as String]));
            } else {
                System.println(Lang.format("DROP seq=$1$", [dropped[:seq] as Number]));
            }
            _pending.remove(_pending[0]);
        }
        _pending.add(item);
    }

    private function _enqueueSessionStart() as Void {
        if (_getSessionEndpoint().length() == 0) {
            return;
        }
        _enqueueItem({:kind => "sess", :seq => 0, :event => "start",
            :url => _getSessionEndpoint(), :params => _sessionParams("start", 0)});
        System.println("SESSSTART");
    }

    private function _enqueueSessionEnd() as Void {
        if (_getSessionEndpoint().length() == 0) {
            return;
        }
        var totalReadings = _nextSeq - 1;
        _enqueueItem({:kind => "sess", :seq => 0, :event => "end",
            :url => _getSessionEndpoint(), :params => _sessionParams("end", totalReadings)});
        System.println(Lang.format("SESSEND sent=$1$", [_sent]));
    }

    private function _sessionParams(event as String, totalReadings as Number) as Dictionary {
        var token = _getToken();
        var deviceId = _getDeviceId();
        var params = {
            "sessionId" => _sessionId,
            "deviceId" => deviceId,
            "event" => event
        } as Dictionary;
        if (event.equals("end")) {
            params["totalReadings"] = totalReadings;
        }
        if (token.length() > 0) {
            params["token"] = token;
        }
        return params;
    }

    // One request in flight across uploads and pairing: kind tags who handles
    // the response callback.
    private function _startRequest(
        kind as String, url as String, params as Dictionary<Object, Object>,
        seq as Number, ev as String
    ) as Boolean {
        _inFlight = true;
        _inFlightKind = kind;
        _inFlightSeq = seq;
        _inFlightEvent = ev;
        _inFlightStartMs = System.getTimer();
        // The body option is CIQ 6.0.3+; Venu 3 (5.2.0) drops it and posts
        // content-length 0. The JSON Content-Type header makes makeWebRequest
        // serialize the parameters Dictionary as the request body.
        var options = {
            :method => Communications.HTTP_REQUEST_METHOD_POST,
            :headers => {
                "Content-Type" => Communications.REQUEST_CONTENT_TYPE_JSON
            },
            :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
        };
        try {
            Communications.makeWebRequest(url, params, options, method(:onWebResponse));
            return true;
        } catch (e) {
            _inFlight = false;
            return false;
        }
    }

    private function _pumpUpload() as Void {
        if (_mode != MODE_COLLECTING) {
            return;
        }
        if (_inFlight || _pending.size() == 0) {
            return;
        }
        var row = _pending[0] as Dictionary;
        var url = row[:url] as String;
        if (url.length() == 0) {
            return;
        }
        var kind = row[:kind] as String;
        var seq = row[:seq] as Number;
        var ev = row[:event] as String;
        var params = row[:params] as Dictionary<Object, Object>;
        if (!_startRequest(kind, url, params, seq, ev)) {
            var now = System.getTimer();
            var ms = now - _inFlightStartMs;
            _hasCode = true;
            _lastCode = -1;
            if (kind.equals("sess")) {
                System.println(Lang.format("SESSPOST event=$1$ code=$2$ ms=$3$", [ev, -1, ms]));
            } else {
                System.println(Lang.format("POST seq=$1$ code=$2$ ms=$3$", [seq, -1, ms]));
            }
            _nextRetryMs = now + _backoffMs;
            _backoffMs = _backoffMs * 2;
            if (_backoffMs > MAX_RETRY_MS) {
                _backoffMs = MAX_RETRY_MS;
            }
        }
    }

    public function onWebResponse(responseCode as Number, data as Communications.ContentType or Null) as Void {
        var now = System.getTimer();
        var ms = now - _inFlightStartMs;
        var kind = _inFlightKind;
        _inFlight = false;
        _hasCode = true;
        _lastCode = responseCode;
        if (kind.equals("pair_req")) {
            _onPairRequestResponse(responseCode, data, now);
            WatchUi.requestUpdate();
            return;
        }
        if (kind.equals("pair_claim")) {
            _onPairClaimResponse(responseCode, data, now);
            WatchUi.requestUpdate();
            return;
        }
        var seq = _inFlightSeq;
        var ev = _inFlightEvent;
        if (kind.equals("sess")) {
            System.println(Lang.format("SESSPOST event=$1$ code=$2$ ms=$3$", [ev, responseCode, ms]));
        } else {
            System.println(Lang.format("POST seq=$1$ code=$2$ ms=$3$", [seq, responseCode, ms]));
        }
        if (responseCode == 401 && _mode == MODE_COLLECTING) {
            _onUploadUnauthorized(now);
            WatchUi.requestUpdate();
            return;
        }
        if (responseCode == 200) {
            if (_pending.size() > 0) {
                _pending.remove(_pending[0]);
            }
            if (kind.equals("row")) {
                _sent += 1;
            }
            _backoffMs = RETRY_MS;
            _nextRetryMs = 0;
            if (_pending.size() > 0) {
                _pumpUpload();
            }
        } else {
            _nextRetryMs = now + _backoffMs;
            _backoffMs = _backoffMs * 2;
            if (_backoffMs > MAX_RETRY_MS) {
                _backoffMs = MAX_RETRY_MS;
            }
        }
        WatchUi.requestUpdate();
    }

    public function startFlush() as Void {
        if (_mode != MODE_COLLECTING) {
            return;
        }
        _nextRetryMs = 0;
        _pumpUpload();
        WatchUi.requestUpdate();
    }

    public function onSessionEnd() as Void {
        var timer = _timer;
        if (timer != null) {
            (timer as Timer.Timer).stop();
            _timer = null;
        }
        _timerPeriod = 0;
        if (_mode != MODE_COLLECTING) {
            return;
        }
        _enqueueSessionEnd();
        if (!_inFlight && _pending.size() > 0) {
            _pumpUpload();
        }
        System.println(Lang.format("SESSIONEND sent=$1$ pending=$2$", [_sent, _pending.size()]));
    }

    // ── Credentials / pairing ───────────────────────────────────

    private function _readProperty(key as String) as String {
        try {
            var v = Properties.getValue(key);
            if (v instanceof String) {
                return v as String;
            }
        } catch (e) {
        }
        return "";
    }

    private function _readStorage(key as String) as String {
        try {
            var v = Storage.getValue(key);
            if (v instanceof String) {
                return v as String;
            }
        } catch (e) {
        }
        return "";
    }

    private function _writeStorage(key as String, value as String) as Void {
        try {
            Storage.setValue(key, value);
        } catch (e) {
        }
    }

    private function _deleteStorage(key as String) as Void {
        try {
            Storage.deleteValue(key);
        } catch (e) {
        }
    }

    private function _cleanBase(raw as String) as String {
        var s = raw;
        while (
            s.length() > 0
            && (s.substring(s.length() - 1, s.length()) as String).equals("/")
        ) {
            s = s.substring(0, s.length() - 1) as String;
        }
        return s;
    }

    private function _loadCredentials() as Void {
        var storedToken = _readStorage(KEY_TOKEN);
        var storedDeviceId = _readStorage(KEY_DEVICE_ID);
        var storedEndpoint = _readStorage(KEY_ENDPOINT);
        var storedSessionEndpoint = _readStorage(KEY_SESSION_ENDPOINT);

        _token = storedToken;
        if (_token.length() == 0) {
            _token = _readProperty("token");
        }
        _deviceId = storedDeviceId;
        if (_deviceId.length() == 0) {
            _deviceId = _readProperty("deviceId");
        }
        _endpoint = storedEndpoint;
        if (_endpoint.length() == 0) {
            _endpoint = _readProperty("endpoint");
        }
        _sessionEndpoint = storedSessionEndpoint;
        if (_sessionEndpoint.length() == 0) {
            _sessionEndpoint = _readProperty("sessionEndpoint");
        }
    }

    private function _savePairedCredentials(
        token as String, deviceId as String, endpoint as String,
        sessionEndpoint as String
    ) as Void {
        _token = token;
        _deviceId = deviceId;
        _endpoint = endpoint;
        _sessionEndpoint = sessionEndpoint;
        _writeStorage(KEY_TOKEN, token);
        _writeStorage(KEY_DEVICE_ID, deviceId);
        _writeStorage(KEY_ENDPOINT, endpoint);
        _writeStorage(KEY_SESSION_ENDPOINT, sessionEndpoint);
    }

    private function _clearPairedCredentials() as Void {
        _token = "";
        _deviceId = "";
        _endpoint = "";
        _sessionEndpoint = "";
        _deleteStorage(KEY_TOKEN);
        _deleteStorage(KEY_DEVICE_ID);
        _deleteStorage(KEY_ENDPOINT);
        _deleteStorage(KEY_SESSION_ENDPOINT);
    }

    private function _getEndpoint() as String {
        return _endpoint;
    }

    private function _getSessionEndpoint() as String {
        return _sessionEndpoint;
    }

    private function _getDeviceId() as String {
        return _deviceId;
    }

    private function _getToken() as String {
        return _token;
    }

    private function _modeTimerPeriod() as Number {
        if (_mode == MODE_COLLECTING) {
            return TICK_MS;
        }
        return PAIR_TICK_MS;
    }

    private function _updateTimerForMode() as Void {
        var timer = _timer;
        if (timer == null) {
            return;
        }
        var desired = _modeTimerPeriod();
        if (_timerPeriod == desired) {
            return;
        }
        var t = timer as Timer.Timer;
        t.stop();
        t.start(method(:onTick), desired, true);
        _timerPeriod = desired;
    }

    private function _enterPairRequest(now as Number, delayMs as Number) as Void {
        _mode = MODE_PAIR_REQUEST;
        _pairCode = "";
        _pairState = "waiting...";
        _pairExpiresAtMs = 0;
        _pairNextClaimMs = 0;
        _pairNextActionMs = now + delayMs;
        _pairClaimBackoffMs = PAIR_ERR_MIN_MS;
        _updateTimerForMode();
    }

    private function _pairTick(now as Number) as Void {
        if (_mode == MODE_PAIR_REQUEST) {
            if (_inFlight || now < _pairNextActionMs) {
                return;
            }
            if (_apiBase.length() == 0) {
                _pairState = "PAIR ERR";
                _pairNextActionMs = now + PAIR_REQUEST_RETRY_MS;
                System.println("PAIRERR apiBase");
                return;
            }
            _pairState = "waiting...";
            var params = {
                "client" => "ciq-collector",
                "version" => 1
            } as Dictionary<Object, Object>;
            if (!_startRequest("pair_req", _apiBase + "/ciq/pair/request", params, 0, "")) {
                _pairRequestFailed(now, -1);
            }
            return;
        }
        if (_mode == MODE_PAIR_WAIT) {
            if (_pairCode.length() == 0) {
                return;
            }
            if (now >= _pairExpiresAtMs && !_inFlight) {
                _scheduleNewPairCode(now);
                return;
            }
            if (_inFlight || now < _pairNextClaimMs) {
                return;
            }
            _pairState = "waiting...";
            var params = {"code" => _pairCode} as Dictionary<Object, Object>;
            if (!_startRequest("pair_claim", _apiBase + "/ciq/pair/claim", params, 0, "")) {
                _pairClaimNetworkFailure(now, -1);
            }
        }
    }

    private function _pairRequestFailed(now as Number, code as Number) as Void {
        _pairState = "PAIR ERR";
        _pairCode = "";
        _pairNextActionMs = now + PAIR_REQUEST_RETRY_MS;
        System.println(Lang.format("PAIRERR req=$1$", [code]));
    }

    private function _scheduleNewPairCode(now as Number) as Void {
        System.println("PAIREXP");
        _pairCode = "";
        _pairState = "CODE EXPIRED";
        _mode = MODE_PAIR_REQUEST;
        _pairNextActionMs = now + PAIR_RESTART_DELAY_MS;
        _pairClaimBackoffMs = PAIR_ERR_MIN_MS;
        _updateTimerForMode();
    }

    private function _onUploadUnauthorized(now as Number) as Void {
        System.println("PAIRREVOKE");
        _clearPairedCredentials();
        _pending = [];
        _backoffMs = RETRY_MS;
        _nextRetryMs = 0;
        _enterPairRequest(now, 0);
    }

    private function _enterCollectingAfterPair(now as Number) as Void {
        _mode = MODE_COLLECTING;
        _pending = [];
        _startMs = now;
        _epochStartMs = now;
        _epochRR = [];
        _accelDevSum = 0.0;
        _accelCount = 0;
        _beats = 0;
        _nextSeq = 1;
        _sent = 0;
        _hasLastRow = false;
        _state = "READY";
        _backoffMs = RETRY_MS;
        _nextRetryMs = 0;
        _inFlight = false;
        _sessionId = _newSessionId();
        _pairState = "";
        _updateTimerForMode();
        _enqueueSessionStart();
        if (!_inFlight && _pending.size() > 0) {
            _pumpUpload();
        }
    }

    private function _asDictionary(data as Communications.ContentType or Null) as Dictionary? {
        if (data instanceof Dictionary) {
            return data as Dictionary;
        }
        return null;
    }

    private function _dictString(dict as Dictionary?, key as String) as String {
        if (dict == null) {
            return "";
        }
        var d = dict as Dictionary;
        if (d.hasKey(key)) {
            var v = d[key];
            if (v instanceof String) {
                return v as String;
            }
        }
        return "";
    }

    private function _dictNumber(dict as Dictionary?, key as String) as Number {
        if (dict == null) {
            return 0;
        }
        var d = dict as Dictionary;
        if (d.hasKey(key)) {
            var v = d[key];
            if (v instanceof Number) {
                return v as Number;
            }
        }
        return 0;
    }

    private function _onPairRequestResponse(
        responseCode as Number, data as Communications.ContentType or Null, now as Number
    ) as Void {
        if (responseCode == 200) {
            var dict = _asDictionary(data);
            var code = _dictString(dict, "code");
            var expires = _dictNumber(dict, "expiresInSeconds");
            if (code.length() > 0) {
                if (expires <= 0) {
                    expires = 600;
                }
                _pairCode = code;
                _pairExpiresAtMs = now + expires * 1000;
                _pairNextClaimMs = now + PAIR_POLL_MS;
                _pairClaimBackoffMs = PAIR_ERR_MIN_MS;
                _pairState = "waiting...";
                _mode = MODE_PAIR_WAIT;
                System.println(Lang.format("PAIRREQ exp=$1$", [expires]));
                return;
            }
        }
        _pairRequestFailed(now, responseCode);
    }

    private function _onPairClaimResponse(
        responseCode as Number, data as Communications.ContentType or Null, now as Number
    ) as Void {
        System.println(Lang.format("PAIRCLM code=$1$", [responseCode]));
        if (responseCode == 200) {
            var dict = _asDictionary(data);
            var status = _dictString(dict, "status");
            var deviceId = _dictString(dict, "deviceId");
            var token = _dictString(dict, "token");
            var endpoint = _dictString(dict, "endpoint");
            var sessionEndpoint = _dictString(dict, "sessionEndpoint");
            if (
                status.equals("claimed") && deviceId.length() > 0
                && token.length() > 0
            ) {
                if (endpoint.length() == 0) {
                    endpoint = _apiBase + "/ciq/reading";
                }
                if (sessionEndpoint.length() == 0) {
                    sessionEndpoint = _apiBase + "/ciq/session";
                }
                _savePairedCredentials(token, deviceId, endpoint, sessionEndpoint);
                _pairCode = "";
                System.println("PAIRED");
                _enterCollectingAfterPair(now);
                return;
            }
            _pairClaimNetworkFailure(now, responseCode);
            return;
        }
        if (responseCode == 202 || responseCode == 429) {
            var retry = _dictNumber(_asDictionary(data), "retryAfterSeconds");
            if (retry <= 0) {
                retry = 5;
            }
            _pairState = "waiting...";
            _pairClaimBackoffMs = PAIR_ERR_MIN_MS;
            _pairNextClaimMs = now + retry * 1000;
            return;
        }
        if (responseCode == 404 || responseCode == 410) {
            _scheduleNewPairCode(now);
            return;
        }
        _pairClaimNetworkFailure(now, responseCode);
    }

    private function _pairClaimNetworkFailure(now as Number, code as Number) as Void {
        _pairState = "PAIR ERR";
        System.println(Lang.format("PAIRERR claim=$1$", [code]));
        var delay = _pairClaimBackoffMs;
        if (delay < PAIR_ERR_MIN_MS) {
            delay = PAIR_ERR_MIN_MS;
        }
        _pairNextClaimMs = now + delay;
        var next = delay * 2;
        if (next > PAIR_ERR_MAX_MS) {
            next = PAIR_ERR_MAX_MS;
        }
        _pairClaimBackoffMs = next;
    }

    private function _elapsedSecStr() as String {
        return ((System.getTimer() - _startMs).toFloat() / 1000.0).format("%.0f");
    }

    private function _pad2(v as Number) as String {
        if (v < 10) {
            return "0" + v.format("%d");
        }
        return v.format("%d");
    }

    private function _drawCenteredLines(dc as Graphics.Dc, lines as Array<String>) as Void {
        var font = Graphics.FONT_XTINY;
        var lineH = dc.getFontHeight(font) + 3;
        var y = (dc.getHeight() - (lines.size() * lineH)) / 2;
        for (var i = 0; i < lines.size(); i++) {
            dc.drawText(dc.getWidth() / 2, y, font, lines[i], Graphics.TEXT_JUSTIFY_CENTER);
            y += lineH;
        }
    }

    private function _drawPairing(dc as Graphics.Dc) as Void {
        var now = System.getTimer();
        var codeText = "--";
        if (_pairCode.length() > 0) {
            codeText = _pairCode;
        }
        var expiresText = "--:--";
        if (_pairCode.length() > 0) {
            var remainingMs = _pairExpiresAtMs - now;
            if (remainingMs < 0) {
                remainingMs = 0;
            }
            var totalSec = (remainingMs + 999) / 1000;
            var mins = totalSec / 60;
            var secs = totalSec % 60;
            expiresText = mins.format("%d") + ":" + _pad2(secs);
        }
        var lines = [
            "SLEEP COLLECTOR",
            "PAIR WATCH",
            "CODE " + codeText,
            "expires " + expiresText,
            "enter in app",
            _pairState,
            ""
        ];
        _drawCenteredLines(dc, lines);
    }

    public function onUpdate(dc as Graphics.Dc) as Void {
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);

        if (_mode != MODE_COLLECTING) {
            _drawPairing(dc);
            return;
        }

        var now = System.getTimer();
        var elapsedMin = (now - _startMs).toFloat() / 60000.0;
        var battery = System.getSystemStats().battery;
        var codeText = "-";
        if (_hasCode) {
            codeText = _lastCode.format("%d");
        }
        var lastText = "-/-/-/-";
        if (_hasLastRow) {
            lastText = _lastHr.format("%.1f") + "/" + _lastHrv.format("%.1f") + "/" +
                _lastSpo2.format("%.1f") + "/" + _lastMotion.format("%.2f");
        }
        var stateText = _state;
        if (_beats == 0 && (now - _startMs) >= NO_RR_HINT_MS) {
            stateText = "NO RR - relaunch";
        }

        var lines = [
            "SLEEP COLLECTOR",
            Lang.format("t $1$m bat $2$%", [elapsedMin.format("%.1f"), battery.format("%.1f")]),
            Lang.format("rows $1$/$2$", [_sent, _pending.size()]),
            "last " + lastText,
            Lang.format("beats $1$", [_beats]),
            "st " + stateText + " code " + codeText,
            "sel flush"
        ];
        _drawCenteredLines(dc, lines);
    }
}
