package local.lifetrace;

import android.app.*;
import android.app.usage.*;
import android.content.*;
import android.health.connect.*;
import android.health.connect.datatypes.*;
import android.health.connect.datatypes.Record;
import android.os.*;
import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;

import java.util.function.BooleanSupplier;

final class SyncSource {
    final Context context;
    final String device;
    final BooleanSupplier active;
    SyncSource(Context context,String device,BooleanSupplier active) {
        this.context=context;
        this.device=device;
        this.active=active;
    }
    static final String PREFIX = "android.permission.health.READ_";
    static final Map<Class<? extends Record>, String> TYPES = Map.of(
        StepsRecord.class, "STEPS", HeartRateRecord.class, "HEART_RATE",
        SleepSessionRecord.class, "SLEEP", ExerciseSessionRecord.class, "EXERCISE",
        ActiveCaloriesBurnedRecord.class, "ACTIVE_CALORIES_BURNED",
        OxygenSaturationRecord.class, "OXYGEN_SATURATION");
    boolean usageAllowed() {
        return context.getSystemService(AppOpsManager.class).unsafeCheckOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS, context.getApplicationInfo().uid, context.getPackageName())
            == AppOpsManager.MODE_ALLOWED;
    }
    boolean allowed(String type) { return context.checkSelfPermission(PREFIX+type)==0; }
    private static String iso(Instant time) {
        return DateTimeFormatter.ISO_OFFSET_DATE_TIME.format(time.atZone(ZoneId.systemDefault()).withNano(0));
    }
    interface Sink { void add(String event) throws Exception; }
    boolean granted(String category) {
        return category.equals("USAGE") ? usageAllowed() : allowed(category);
    }
    private void requireAccess(String category) throws InterruptedException {
        if (!active.getAsBoolean()) throw new InterruptedException();
        SyncPolicy.requireRead(true,granted(category));
    }

    void collect(String category,Sink out) throws Exception {
        requireAccess(category);
        Instant end = Instant.now(), begin = end.minus(Duration.ofDays(7));
        if (category.equals("USAGE")) usage(out,begin,end);
        else for (var entry : TYPES.entrySet())
            if (entry.getValue().equals(category)) read(out,entry.getKey(),begin,end);
    }
    /** Reuse the ordinary event identities and collection path; retain only the frozen date. */
    void collectDay(String category,DailyReceipt.Scope scope,Sink out) throws Exception {
        requireAccess(category);
        Instant start=scope.day().atStartOfDay().toInstant(scope.offset());
        Instant end=start.plusSeconds(86400), now=Instant.now();
        if (!start.isBefore(now)) throw new Unavailable();
        Sink select=raw->{
            requireAccess(category);
            JSONObject event=new JSONObject(raw);
            Instant a=OffsetDateTime.parse(event.getString("start")).toInstant();
            Instant b=OffsetDateTime.parse(event.getString("end")).toInstant();
            if (!scope.contains(a,b)) return;
            // Use that same offset for normal v1 upload. Preserve the complete
            // original instants and IDs even when the interval crosses midnight.
            event.put("start",DateTimeFormatter.ISO_OFFSET_DATE_TIME.format(a.atOffset(scope.offset())));
            event.put("end",DateTimeFormatter.ISO_OFFSET_DATE_TIME.format(b.atOffset(scope.offset())));
            out.add(event.toString());
        };
        if ("USAGE".equals(category)) {
            // Older resumes provide context only. Closures after midnight are
            // needed to reconstruct the original (not a clipped) event ID.
            usage(select,start.minus(Duration.ofDays(1)),now);
        } else {
            Instant stop=end.isBefore(now)?end:now;
            // A provider can filter interval records by start. Include bounded
            // context for wake-up dates and time-series samples, then test
            // the selected date on each converted record only.
            Instant begin=(category.equals("SLEEP") || category.equals("HEART_RATE"))
                ?start.minus(Duration.ofDays(7)):start;
            for (var entry:TYPES.entrySet())
                if (entry.getValue().equals(category)) read(select,entry.getKey(),begin,stop);
        }
        requireAccess(category);
    }

    private static final class Found extends Exception {}
    String checkRead(String category) throws InterruptedException {
        // Stop at one record: only report known empty vs readable, never export a value.
        if (!granted(category)) return "not_authorized";
        try {
            collect(category,event->{throw new Found();});
            return "empty";
        } catch (Found e) {
            return "ready";
        } catch (InterruptedException e) {
            throw e;
        } catch (Exception e) {
            return granted(category) ? "read_failed" : "not_authorized";
        }
    }

    private void write(Sink out, boolean hc, String id, Instant a, Instant b, JSONObject data)
            throws Exception {
        if (!active.getAsBoolean()) throw new InterruptedException();
        out.add(new JSONObject().put("v",1).put("kind",hc?"health":"phone")
            .put("source",hc?"health_connect":"android_usage").put("device",device)
            .put("id",id).put("start",iso(a)).put("end",iso(b)).put("data",data).toString());
    }
    void usage(Sink out, Instant begin, Instant end) throws Exception {
        requireAccess("USAGE");
        UsageEvents events = context.getSystemService(UsageStatsManager.class)
            .queryEvents(begin.toEpochMilli(),end.toEpochMilli());
        Sessions sessions = new Sessions((app,a,b) -> {
            requireAccess("USAGE");
            write(out,false,app+"-"+a+"-"+b,Instant.ofEpochMilli(a), Instant.ofEpochMilli(b),
                new JSONObject().put("app",app));
        });
        UsageEvents.Event e = new UsageEvents.Event();
        if (events==null) throw new SecurityException();
        while (events.getNextEvent(e)) {
            if (!active.getAsBoolean()) throw new InterruptedException();
            switch (e.getEventType()) {
                case UsageEvents.Event.ACTIVITY_RESUMED ->
                    sessions.resume(e.getPackageName(), e.getClassName(), e.getTimeStamp());
                case UsageEvents.Event.ACTIVITY_PAUSED ->
                    sessions.pause(e.getPackageName(), e.getClassName(), e.getTimeStamp());
                case UsageEvents.Event.DEVICE_SHUTDOWN, UsageEvents.Event.DEVICE_STARTUP,
                     UsageEvents.Event.SCREEN_NON_INTERACTIVE -> sessions.clear();
            }
        }
    }

    static final class Unavailable extends Exception {}
    <T extends Record> void read(Sink out, Class<T> type, Instant begin, Instant end)
            throws Exception {
        HealthConnectManager manager = context.getSystemService(HealthConnectManager.class);
        if (manager==null) throw new Unavailable();
        long token = -1;
        SyncPolicy.PageCursor cursor=new SyncPolicy.PageCursor();
        String category=TYPES.get(type);
        do {
            requireAccess(category);
            var builder = new ReadRecordsRequestUsingFilters.Builder<>(type)
                .setTimeRangeFilter(new TimeInstantRangeFilter.Builder().setStartTime(begin).setEndTime(end).build()).setPageSize(500);
            if (token != -1) builder.setPageToken(token);
            var future = new CompletableFuture<ReadRecordsResponse<T>>();
            manager.readRecords(builder.build(), context.getMainExecutor(),
                new OutcomeReceiver<ReadRecordsResponse<T>,HealthConnectException>() {
                    public void onResult(ReadRecordsResponse<T> result) { future.complete(result); }
                    public void onError(HealthConnectException e) { future.completeExceptionally(e); }
                });
            var page = future.get(60,TimeUnit.SECONDS);
            // Permission can change while waiting on the provider callback.
            requireAccess(category);
            for (T record : page.getRecords()) {
                requireAccess(category);
                convert(out,record);
            }
            token = page.getNextPageToken();
            try {
                if (!cursor.advance(token)) break;
            } catch (IllegalArgumentException e) {
                throw new Unavailable();
            }
        } while (true);
    }

    private void convert(Sink out, Record record) throws Exception {
        String id = record.getMetadata().getId();
        JSONObject data = new JSONObject().put("origin",
            record.getMetadata().getDataOrigin().getPackageName());
        if (record instanceof HeartRateRecord heart) {
            int index = 0;
            for (var sample : heart.getSamples()) {
                Instant t = sample.getTime();
                write(out,true,id+"-"+index++,t,t,data.put("metric","heart_rate")
                    .put("unit","bpm").put("value",sample.getBeatsPerMinute()));
            }
        } else if (record instanceof OxygenSaturationRecord oxygen) {
            write(out,true,id,oxygen.getTime(),oxygen.getTime(),data.put("metric","spo2")
                .put("unit","%").put("value",oxygen.getPercentage().getValue()));
        } else if (record instanceof IntervalRecord interval) {
            Instant a = interval.getStartTime(), b = interval.getEndTime();
            if (record instanceof StepsRecord steps)
                data.put("metric","steps").put("unit","count").put("value",steps.getCount());
            else if (record instanceof ActiveCaloriesBurnedRecord calories)
                data.put("metric","calories").put("unit","kcal")
                    .put("value",calories.getEnergy().getInCalories()/1000.0);
            else data.put("metric",record instanceof SleepSessionRecord?"sleep":"exercise")
                .put("unit","min").put("value",Duration.between(a,b).toMillis()/60000.0);
            write(out,true,id,a,b,data);
        }
    }
}
