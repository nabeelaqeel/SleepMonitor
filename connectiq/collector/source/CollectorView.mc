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
// bounded pending queue, sequential HTTPS POST upload with retry.
class CollectorView extends WatchUi.View {
    private const EPOCH_MS = 60000;
    private const EPOCH_SLACK_MS = 500;
    private const TICK_MS = 30000;
    private const RETRY_MS = 30000;
    private const MAX_RETRY_MS = 60000;
    private const MAX_PENDING = 120;
    private const NO_RR_HINT_MS = 30000;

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

    private var _timer as Timer.Timer? = null;

    public function initialize() {
        WatchUi.View.initialize();
        _startMs = System.getTimer();
        _epochStartMs = _startMs;
        _sessionId = Lang.format("ciq-$1$-$2$-$3$", [Time.now().value(), System.getTimer(), Math.rand()]);
        _epochRR = [];
        _pending = [];
        _refreshToken();
        _enqueueSessionStart();
    }

    public function onShow() as Void {
        if (_timer == null) {
            _timer = new Timer.Timer();
            _timer.start(method(:onTick), TICK_MS, true);
        }
        if (!_inFlight && _pending.size() > 0) {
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
    }

    public function onTick() as Void {
        var now = System.getTimer();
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
        WatchUi.requestUpdate();
    }

    public function handleSensorData(data as Sensor.SensorData) as Void {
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
        var token = _refreshToken();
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

    private function _enqueue(seq as Number, params as Dictionary) as Void {
        _enqueueItem({:kind => "row", :seq => seq, :event => "",
            :url => _getEndpoint(), :params => params});
    }

    private function _enqueueItem(item as Dictionary) as Void {
        if (_pending.size() >= MAX_PENDING) {
            var dropped = _pending[0] as Dictionary;
            var droppedKind = dropped[:kind] as String;
            if (droppedKind == "sess") {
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
        var token = _refreshToken();
        var deviceId = _getDeviceId();
        var params = {
            "sessionId" => _sessionId,
            "deviceId" => deviceId,
            "event" => event
        } as Dictionary;
        if (event == "end") {
            params["totalReadings"] = totalReadings;
        }
        if (token.length() > 0) {
            params["token"] = token;
        }
        return params;
    }

    private function _pumpUpload() as Void {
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
        } catch (e) {
            _inFlight = false;
            var now = System.getTimer();
            var ms = now - _inFlightStartMs;
            _hasCode = true;
            _lastCode = -1;
            if (kind == "sess") {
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
        var seq = _inFlightSeq;
        var ev = _inFlightEvent;
        _inFlight = false;
        _hasCode = true;
        _lastCode = responseCode;
        if (kind == "sess") {
            System.println(Lang.format("SESSPOST event=$1$ code=$2$ ms=$3$", [ev, responseCode, ms]));
        } else {
            System.println(Lang.format("POST seq=$1$ code=$2$ ms=$3$", [seq, responseCode, ms]));
        }
        if (responseCode == 200) {
            if (_pending.size() > 0) {
                _pending.remove(_pending[0]);
            }
            if (kind == "row") {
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
        _enqueueSessionEnd();
        if (!_inFlight && _pending.size() > 0) {
            _pumpUpload();
        }
        System.println(Lang.format("SESSIONEND sent=$1$ pending=$2$", [_sent, _pending.size()]));
    }

    private function _getEndpoint() as String {
        try {
            var v = Properties.getValue("endpoint");
            if (v instanceof String) {
                return v as String;
            }
        } catch (e) {
        }
        return "";
    }

    private function _getSessionEndpoint() as String {
        try {
            var v = Properties.getValue("sessionEndpoint");
            if (v instanceof String) {
                return v as String;
            }
        } catch (e) {
        }
        return "";
    }

    private function _getDeviceId() as String {
        try {
            var v = Properties.getValue("deviceId");
            if (v instanceof String && (v as String).length() > 0) {
                return v as String;
            }
        } catch (e) {
        }
        return "venu3-ciq-001";
    }

    private function _refreshToken() as String {
        var token = "";
        try {
            var v = Properties.getValue("token");
            if (v instanceof String) {
                token = v as String;
            }
        } catch (e) {
            token = "";
        }
        try {
            var stored = Storage.getValue("token");
            var storedStr = "";
            if (stored instanceof String) {
                storedStr = stored as String;
            }
            if (storedStr != token) {
                Storage.setValue("token", token);
            }
        } catch (e) {
        }
        return token;
    }

    private function _elapsedSecStr() as String {
        return ((System.getTimer() - _startMs).toFloat() / 1000.0).format("%.0f");
    }

    public function onUpdate(dc as Graphics.Dc) as Void {
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);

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

        var font = Graphics.FONT_XTINY;
        var lineH = dc.getFontHeight(font) + 3;
        var y = (dc.getHeight() - (lines.size() * lineH)) / 2;
        for (var i = 0; i < lines.size(); i++) {
            dc.drawText(dc.getWidth() / 2, y, font, lines[i], Graphics.TEXT_JUSTIFY_CENTER);
            y += lineH;
        }
    }
}
