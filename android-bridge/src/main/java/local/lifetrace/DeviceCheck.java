package local.lifetrace;

import java.util.*;

/** Bounded diagnostic wire summary. It accepts no event content or file metadata. */
final class DeviceCheck {
    static final int MAX_COUNT = 10000;
    static final Map<String,String> CATEGORIES = Map.of(
        "USAGE","usage", "STEPS","steps", "ACTIVE_CALORIES_BURNED","calories",
        "SLEEP","sleep", "EXERCISE","exercise", "HEART_RATE","heart_rate",
        "OXYGEN_SATURATION","spo2", "RECORDING","recording");
    static final Set<String> STATES = Set.of("unknown","not_authorized","read_failed","empty","ready");

    static final class Summary {
        final String state;
        final Integer queued,awaiting;
        Summary(String state,Integer queued,Integer awaiting) {
            if (!STATES.contains(state)) throw new IllegalArgumentException("Invalid diagnostic state");
            if ("unknown".equals(state) || "not_authorized".equals(state)) {
                queued=null;
                awaiting=null;
            }
            if (queued!=null) queued=Math.min(Math.max(0,queued),MAX_COUNT);
            if (awaiting!=null) {
                if (queued==null) throw new IllegalArgumentException("Missing queue count");
                awaiting=Math.min(Math.max(0,awaiting),queued);
            }
            this.state=state; this.queued=queued; this.awaiting=awaiting;
        }
    }
    static String payload(Map<String,Summary> sources) {
        if (sources.isEmpty()) throw new IllegalArgumentException("No selected diagnostic category");
        StringJoiner out=new StringJoiner(",","{\"v\":1,\"sources\":{","}}");
        sources.forEach((key,summary)->{
            String source=CATEGORIES.get(key);
            if (source==null) throw new IllegalArgumentException("Invalid category");
            String value="\""+source+"\":{\"state\":\""+summary.state+"\"";
            if (summary.queued!=null) value+=",\"queued\":"+summary.queued;
            if (summary.awaiting!=null) value+=",\"awaiting\":"+summary.awaiting;
            out.add(value+"}");
        });
        return out.toString();
    }
}
