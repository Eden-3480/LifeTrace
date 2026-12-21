package local.lifetrace;

import android.app.*;
import android.app.usage.*;
import android.content.*;
import android.health.connect.*;
import android.health.connect.datatypes.*;
import android.health.connect.datatypes.Record;
import android.net.Uri;
import android.os.*;
import android.provider.Settings;
import android.widget.*;
import java.io.*;
import java.time.*;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;

public class Main extends Activity {
    private static final String PREFIX = "android.permission.health.READ_";
    private static final Map<Class<? extends Record>, String> TYPES = Map.of(
        StepsRecord.class, "STEPS", HeartRateRecord.class, "HEART_RATE",
        SleepSessionRecord.class, "SLEEP", ExerciseSessionRecord.class, "EXERCISE",
        ActiveCaloriesBurnedRecord.class, "ACTIVE_CALORIES_BURNED",
        OxygenSaturationRecord.class, "OXYGEN_SATURATION");
    private TextView status;
    private Button save;
    private String device;
    private volatile boolean visible;
    private int health, phone;
    private SyncPanel sync;
    private AudioPanel audio;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(48,80,48,48);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(box);
        setContentView(scroll);
        TextView info = new TextView(this);
        info.setTextSize(18);
        info.setText("LifeTrace  ·  隐私与同步\n\n读取过去 7 天已授权的步数、活动热量、睡眠、运动、心率、血氧及应用前台时间和包名。手动导出全部授权项目为敏感明文，请妥善保存。配对后仅同步勾选项至个人电脑，离线加密排队。可在系统设置撤销授权。\n");
        box.addView(info);
        if ("android.intent.action.VIEW_PERMISSION_USAGE".equals(getIntent().getAction())) return;
        SharedPreferences prefs = getPreferences(0);
        device = prefs.getString("device", "android-" + UUID.randomUUID());
        prefs.edit().putString("device", device).apply();
        Button hc = new Button(this);
        hc.setText("选择健康权限");
        hc.setOnClickListener(v -> {
            try {
                requestPermissions(TYPES.values().stream().map(s -> PREFIX+s).toArray(String[]::new),1);
            } catch (RuntimeException e) { status.setText("无法请求权限，请检查 Health Connect"); }
        });
        box.addView(hc);
        Button usage = new Button(this);
        usage.setText("打开使用情况访问权限设置");
        usage.setOnClickListener(v -> {
            try { startActivity(new Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)); }
            catch (ActivityNotFoundException e) { status.setText("请在设置中搜索使用情况访问权限"); }
        });
        box.addView(usage);
        save = new Button(this);
        save.setText("导出全部已授权项目");
        save.setOnClickListener(v -> startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
            .addCategory(Intent.CATEGORY_OPENABLE).setType("application/octet-stream")
            .putExtra(Intent.EXTRA_TITLE,"LifeTrace-"+LocalDate.now()+".jsonl"),2));
        box.addView(save);
        status = new TextView(this);
        box.addView(status);
        sync = new SyncPanel(this,box,device);
        audio = new AudioPanel(this,box,false);
    }

    private boolean usageAllowed() {
        return getSystemService(AppOpsManager.class).unsafeCheckOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS, getApplicationInfo().uid, getPackageName())
            == AppOpsManager.MODE_ALLOWED;
    }
    private boolean allowed(String type) { return checkSelfPermission(PREFIX+type)==0; }
    @Override protected void onResume() {
        super.onResume();
        visible = true;
        if (save != null && save.isEnabled()) status.setText("健康权限 "+
            TYPES.values().stream().filter(this::allowed).count()+"/6，应用使用记录"+
            (usageAllowed() ? "已授权" : "未授权"));
        if (sync!=null) sync.resume();
        if (audio!=null) audio.resume();
    }
    @Override protected void onPause() {
        visible = false;
        if (sync!=null) sync.pause();
        if (audio!=null) audio.pause();
        super.onPause();
    }
    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request,result,data);
        if (request==13 && result==RESULT_OK && data!=null && data.getData()!=null && audio!=null) {
            save.post(()->audio.selected(data.getData()));
            return;
        }
        if (request!=2 || result!=RESULT_OK || data==null || data.getData()==null) return;
        save.setEnabled(false);
        status.setText("正在读取，请保持前台…");
        save.post(() -> new Thread(() -> export(data.getData())).start());
    }
    private void show(String message) {
        runOnUiThread(() -> { status.setText(message); save.setEnabled(true); });
    }
    private void export(Uri uri) {
        Instant end = Instant.now(), begin = end.minus(Duration.ofDays(7));
        health = phone = 0;
        try (Writer out = new BufferedWriter(new OutputStreamWriter(
                getContentResolver().openOutputStream(uri,"wt"),"UTF-8"))) {
            if (usageAllowed()) usage(line -> { out.write(line+"\n"); phone++; },begin,end);
            for (var entry : TYPES.entrySet())
                if (allowed(entry.getValue())) read(line -> { out.write(line+"\n"); health++; },entry.getKey(),begin,end);
        } catch (Exception e) {
            show("导出中断，请删除不完整文件并重试。"+e.getClass().getSimpleName());
            return;
        }
        show("已保存。健康 "+health+" 条，应用 "+phone+" 段。零条时请检查权限和来源数据。");
    }

    private static String iso(Instant time) {
        return DateTimeFormatter.ISO_OFFSET_DATE_TIME.format(time.atZone(ZoneId.systemDefault()).withNano(0));
    }
    interface Sink { void add(String event) throws Exception; }
    boolean granted(String category) {
        return category.equals("USAGE") ? usageAllowed() : allowed(category);
    }
    void collect(String category,Sink out) throws Exception {
        Instant end = Instant.now(), begin = end.minus(Duration.ofDays(7));
        if (category.equals("USAGE")) usage(out,begin,end);
        else for (var entry : TYPES.entrySet())
            if (entry.getValue().equals(category)) read(out,entry.getKey(),begin,end);
    }
    private void write(Sink out, boolean hc, String id, Instant a, Instant b, JSONObject data)
            throws Exception {
        if (!visible) throw new InterruptedException();
        out.add(new JSONObject().put("v",1).put("kind",hc?"health":"phone")
            .put("source",hc?"health_connect":"android_usage").put("device",device)
            .put("id",id).put("start",iso(a)).put("end",iso(b)).put("data",data).toString());
    }
    private void usage(Sink out, Instant begin, Instant end) throws Exception {
        UsageEvents events = getSystemService(UsageStatsManager.class)
            .queryEvents(begin.toEpochMilli(),end.toEpochMilli());
        Sessions sessions = new Sessions((app,a,b) -> write(out,false,app+"-"+a+"-"+b,
            Instant.ofEpochMilli(a), Instant.ofEpochMilli(b), new JSONObject().put("app",app)));
        UsageEvents.Event e = new UsageEvents.Event();
        while (events.getNextEvent(e)) {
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

    private <T extends Record> void read(Sink out, Class<T> type, Instant begin, Instant end)
            throws Exception {
        HealthConnectManager manager = getSystemService(HealthConnectManager.class);
        long token = -1;
        do {
            if (!visible) throw new InterruptedException();
            var builder = new ReadRecordsRequestUsingFilters.Builder<>(type)
                .setTimeRangeFilter(new TimeInstantRangeFilter.Builder().setStartTime(begin).setEndTime(end).build()).setPageSize(500);
            if (token != -1) builder.setPageToken(token);
            var future = new CompletableFuture<ReadRecordsResponse<T>>();
            manager.readRecords(builder.build(), getMainExecutor(),
                new OutcomeReceiver<ReadRecordsResponse<T>,HealthConnectException>() {
                    public void onResult(ReadRecordsResponse<T> result) { future.complete(result); }
                    public void onError(HealthConnectException e) { future.completeExceptionally(e); }
                });
            var page = future.get(60,TimeUnit.SECONDS);
            for (T record : page.getRecords()) convert(out,record);
            token = page.getNextPageToken();
        } while (token != -1);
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

