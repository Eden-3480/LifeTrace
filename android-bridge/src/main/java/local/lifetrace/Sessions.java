package local.lifetrace;

import java.util.*;

final class Sessions {
    interface Sink { void emit(String app, long start, long end) throws Exception; }
    private final Sink sink;
    private final Map<String, Map<String,Long>> open = new HashMap<>();
    Sessions(Sink sink) { this.sink = sink; }

    void resume(String app, String activity, long time) {
        open.computeIfAbsent(app, ignored -> new HashMap<>()).merge(activity, time, Math::min);
    }

    void pause(String app, String activity, long time) throws Exception {
        Map<String,Long> running = open.get(app);
        if (running == null) return;
        Long start = running.remove(activity);
        if (start == null) return;
        if (running.isEmpty()) {
            open.remove(app);
            if (time / 1000 > start / 1000) sink.emit(app, start, time);
        } else {
            String other = running.keySet().iterator().next();
            running.merge(other, start, Math::min);
        }
    }
    void clear() { open.clear(); }
}
