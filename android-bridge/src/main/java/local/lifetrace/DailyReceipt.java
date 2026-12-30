package local.lifetrace;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.time.*;
import java.util.*;

/** Foreground daily protocol shared by the Activity and the JVM HTTPS probe. */
final class DailyReceipt {
    static final String PATH="sync/day-check";
    static final int PAGE=100, PAGES=100, MAX=PAGE*PAGES;
    static final List<String> STATES=List.of("verified","missing","conflict","expired","unknown");
    private DailyReceipt() {}

    record Scope(LocalDate day,ZoneOffset offset,String source) {
        Scope {
            if (offset.getTotalSeconds()%60!=0 || Math.abs(offset.getTotalSeconds())>840*60
                || !List.of("usage","steps","calories","sleep","exercise","heart_rate","spo2").contains(source))
                throw new IllegalArgumentException("Invalid day scope");
        }
        boolean contains(Instant start,Instant end) {
            return day.equals(("sleep".equals(source)?end:start).atOffset(offset).toLocalDate());
        }
    }
    record Stamp(String uid,String version) {
        Stamp {
            if (!uid.matches("[a-f0-9]{64}") || !version.matches("[a-f0-9]{64}"))
                throw new IllegalArgumentException("Invalid fingerprint");
        }
    }
    record Reply(String state,List<String> states) {}
    record Result(boolean known,List<Stamp> missing,List<Integer> counts) {}
    interface Sender { Reply send(String json) throws Exception; }

    static String source(String category) {
        return switch (category) {
            case "USAGE" -> "usage";
            case "STEPS" -> "steps";
            case "ACTIVE_CALORIES_BURNED" -> "calories";
            case "SLEEP" -> "sleep";
            case "EXERCISE" -> "exercise";
            case "HEART_RATE" -> "heart_rate";
            case "OXYGEN_SATURATION" -> "spo2";
            default -> throw new IllegalArgumentException("Invalid source");
        };
    }

    private static String jsonQuote(String value) {
        // Same UTF-8 JSON string escaping as the v1 Python stable UID. In
        // particular, JSON libraries that escape a literal slash may differ.
        StringBuilder out=new StringBuilder().append('"');
        for (int i=0;i<value.length();i++) {
            char c=value.charAt(i);
            switch (c) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\b' -> out.append("\\b");
                case '\f' -> out.append("\\f");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                default -> {
                    if (c<32) out.append(String.format(Locale.ROOT,"\\u%04x",(int)c));
                    else out.append(c);
                }
            }
        }
        return out.append('"').toString();
    }

    private static String micros(Instant t) {
        return Long.toString(Math.addExact(Math.multiplyExact(t.getEpochSecond(),1_000_000L),t.getNano()/1000));
    }

    static Stamp fingerprint(String kind,String origin,String device,String id,Instant start,Instant end,String... data) {
        String uid=Transport.digest(("["+jsonQuote(kind)+","+jsonQuote(origin)+","
            +jsonQuote(device)+","+jsonQuote(id)+"]").getBytes(StandardCharsets.UTF_8));
        String version=Transport.digest((uid+"\0"+micros(start)+"\0"+micros(end)+"\0"
            +String.join("\0",data)).getBytes(StandardCharsets.UTF_8));
        return new Stamp(uid,version);
    }

    static String number(double v) {
        if (!Double.isFinite(v)) throw new IllegalArgumentException("Invalid reading");
        return String.format(Locale.ROOT,"%016x",Double.doubleToLongBits(v));
    }

    static String nonce() { return UUID.randomUUID().toString().replace("-",""); }

    static String body(Scope scope,String run,int page,boolean last,boolean known,List<Stamp> values) {
        if (!run.matches("[a-f0-9]{32}") || page<0 || page>=PAGES || values.size()>PAGE
                || (!known && (!values.isEmpty() || page!=0 || !last)))
            throw new IllegalArgumentException("Invalid day page");
        StringJoiner items=new StringJoiner(",","[","]");
        for (Stamp value:values) items.add("[\""+value.uid()+"\",\""+value.version()+"\"]");
        return "{\"v\":1,\"day\":\""+scope.day()+"\",\"offset\":"+scope.offset().getTotalSeconds()/60
            +",\"source\":\""+scope.source()+"\",\"run\":\""+run+"\",\"page\":"+page
            +",\"last\":"+last+",\"state\":\""+(known?"ready":"unknown")+"\",\"items\":"+items+"}";
    }

    static Result verify(Scope scope,List<Stamp> values,Transport.Guard permitted,Sender sender) throws Exception {
        if (values.size()>MAX || values.stream().map(Stamp::uid).distinct().count()!=values.size())
            throw new IllegalArgumentException("Incomplete or ambiguous source");
        String run=nonce();
        List<Stamp> missing=new ArrayList<>();
        int[] counts=new int[STATES.size()];
        int pages=Math.max(1,(values.size()+PAGE-1)/PAGE);
        for (int i=0;i<pages;i++) {
            permitted.check();
            boolean last=i+1==pages;
            List<Stamp> subset=values.subList(i*PAGE,Math.min((i+1)*PAGE,values.size()));
            Reply reply=sender.send(body(scope,run,i,last,true,subset));
            permitted.check();
            if (reply.states().size()!=subset.size() ||
                (last ? !List.of("ready","unknown").contains(reply.state()) : !"partial".equals(reply.state())))
                throw new IOException("Unexpected day page");
            for (int j=0;j<subset.size();j++) {
                String state=reply.states().get(j);
                int code=STATES.indexOf(state);
                if (code<0) throw new IOException("Unexpected receipt state");
                counts[code]++;
                if (code==1) missing.add(subset.get(j));
            }
            if (last && "unknown".equals(reply.state()))
                return new Result(false,List.of(),List.of());
        }
        return new Result(true,List.copyOf(missing),List.of(counts[0],counts[1],counts[2],counts[3],counts[4]));
    }
}
