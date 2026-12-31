import Toybox.Lang;
import Toybox.WatchUi;

class CollectorDelegate extends WatchUi.BehaviorDelegate {
    private var _view as CollectorView;

    public function initialize(view as CollectorView) {
        WatchUi.BehaviorDelegate.initialize();
        _view = view;
    }

    // Upper-right short press (and screen tap on Venu 3): immediate upload attempt.
    public function onSelect() as Boolean {
        _view.startFlush();
        return true;
    }
}
