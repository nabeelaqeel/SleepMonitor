import Toybox.Lang;
import Toybox.WatchUi;

class SpikeDelegate extends WatchUi.BehaviorDelegate {
    private var _view as SpikeView;

    public function initialize(view as SpikeView) {
        WatchUi.BehaviorDelegate.initialize();
        _view = view;
    }

    // Select button: fire the 10-request latency burst.
    public function onSelect() as Boolean {
        _view.startPostBurst();
        return true;
    }

    // Venu 3 delivers a screen tap as Select, so probes use Menu/swipes instead.
    public function onTap(clickEvent as WatchUi.ClickEvent) as Boolean {
        _view.startProbe();
        return true;
    }

    // Menu (held lower-right): v5 diagnostic probe sequence.
    public function onMenu() as Boolean {
        _view.startProbe();
        return true;
    }

    public function onNextPage() as Boolean {
        _view.startProbe();
        return true;
    }

    public function onPreviousPage() as Boolean {
        _view.startProbe();
        return true;
    }
}
