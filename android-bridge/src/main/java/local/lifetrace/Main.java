package local.lifetrace;

import android.app.*;
import android.content.*;
import android.net.Uri;
import android.os.*;
import android.provider.Settings;
import android.widget.*;
import java.io.*;
import java.time.*;
import java.util.*;

public class Main extends Activity {
    private SyncSource source;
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
        source=new SyncSource(this,device,()->visible);
        Button hc = new Button(this);
        hc.setText("选择健康权限");
        hc.setOnClickListener(v -> {
            try {
                requestPermissions(SyncSource.TYPES.values().stream().map(s -> SyncSource.PREFIX+s).toArray(String[]::new),1);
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
        audio.bindPairingChanged(sync::pairingChanged);
    }

    void refreshAudioQueue() { if (audio!=null) audio.refreshQueue(); }

    @Override protected void onResume() {
        super.onResume();
        visible = true;
        if (save != null && save.isEnabled()) status.setText("健康权限 "+
            SyncSource.TYPES.values().stream().filter(source::allowed).count()+"/6，应用使用记录"+
            (source.usageAllowed() ? "已授权" : "未授权"));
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
        if (request==13 && result==RESULT_OK && data!=null && audio!=null) {
            save.post(()->audio.selected(data));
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
            if (source.usageAllowed()) source.usage(line -> { out.write(line+"\n"); phone++; },begin,end);
            for (var entry : SyncSource.TYPES.entrySet())
                if (source.allowed(entry.getValue())) source.read(line -> { out.write(line+"\n"); health++; },entry.getKey(),begin,end);
        } catch (Exception e) {
            show("导出中断，请删除不完整文件并重试。"+e.getClass().getSimpleName());
            return;
        }
        show("已保存。健康 "+health+" 条，应用 "+phone+" 段。零条时请检查权限和来源数据。");
    }

}
