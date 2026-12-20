package local.lifetrace;

import android.content.SharedPreferences;
import android.os.*;
import android.widget.*;
import java.io.*;
import java.time.LocalDateTime;
import java.util.*;
import java.util.concurrent.*;
import javax.net.ssl.SSLException;
import org.json.*;

final class SyncPanel {
    private static final ExecutorService WORK = Executors.newSingleThreadExecutor();
    private final Main main;
    private final String device;
    private final SharedPreferences prefs;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Map<String,CheckBox> choices = new LinkedHashMap<>();
    private final CheckBox auto;
    private final EditText input;
    private final TextView state;
    private final Button find,pair,now,forget;
    private volatile boolean active;
    private boolean busy,paired,initializing=true;
    private final Runnable tick = () -> { if (active && !busy && paired && enabled()) start(this::sync); };
    private boolean enabled() { return prefs.getBoolean("auto",false); }
    private void schedule(long delay) {
        handler.removeCallbacks(tick);
        if (active && enabled() && paired && !busy) handler.postDelayed(tick,delay);
    }
    void resume() { active=true; schedule(1500); }
    void pause() { active=false; handler.removeCallbacks(tick); }

    private Button button(LinearLayout box,String label,Runnable action) {
        Button b = new Button(main);
        b.setText(label);
        b.setOnClickListener(v -> action.run());
        box.addView(b);
        return b;
    }

    SyncPanel(Main main,LinearLayout box,String device) {
        this.main = main;
        this.device = device;
        prefs = main.getSharedPreferences("sync",0);
        TextView help = new TextView(main);
        help.setText("\n局域网同步  ·  用系统扫码后复制并粘贴电脑配对串。也可发现电脑，逐字核对指纹后补上一次性码。请勿使用陌生人提供的配对串。\n");
        box.addView(help);
        input = new EditText(main);
        input.setHint("LT12|IP|端口|指纹|一次性码");
        input.setSaveEnabled(false);
        input.setImportantForAutofill(android.view.View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        input.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        box.addView(input);
        find = button(box,"发现电脑",() -> start(db -> {
            String endpoint = Transport.discover();
            handler.post(() -> input.setText(endpoint+"|"));
            return "请核对电脑指纹\n"+Transport.parse(endpoint,false)[3]+"\n一致后在末尾填写一次性码";
        }));
        pair = button(box,"确认配对",() -> {
            String line = input.getText().toString().trim();
            start(db -> connect(db,line));
        });
        String[] keys = {"USAGE","STEPS","ACTIVE_CALORIES_BURNED","SLEEP","EXERCISE","HEART_RATE","OXYGEN_SATURATION"};
        String[] titles = {"应用使用时间与包名","步数","活动热量","睡眠","运动","心率","血氧"};
        for (int i=0;i<keys.length;i++) {
            String key = keys[i];
            CheckBox c = new CheckBox(main);
            c.setText(titles[i]);
            c.setChecked(prefs.getBoolean(key,false));
            c.setOnCheckedChangeListener((v,on) -> prefs.edit().putBoolean(key,on).apply());
            choices.put(key,c);
            box.addView(c);
        }
        auto = new CheckBox(main);
        auto.setText("仅在前台自动同步勾选项（打开时及每 5 分钟）");
        auto.setChecked(enabled());
        auto.setOnCheckedChangeListener((v,on) -> {
            prefs.edit().putBoolean("auto",on).apply();
            schedule(1500);
        });
        box.addView(auto);
        now = button(box,"立即同步勾选项",() -> start(this::sync));
        state = new TextView(main);
        state.setTextIsSelectable(true);
        box.addView(state);
        forget = button(box,"解除配对并清空手机队列",() ->
            new android.app.AlertDialog.Builder(main).setMessage("清除待发事件和配对信息？已导入电脑的记录会保留。")
                .setPositiveButton("解除",(d,w) -> start(this::disconnect)).setNegativeButton("取消",null).show());
        start(db -> prefs.getString("last",""));
    }

    interface Job { String run(SyncStore db) throws Exception; }
    private void controls() {
        pair.setEnabled(!busy && !paired);
        find.setEnabled(!busy && !paired);
        input.setEnabled(!busy && !paired);
        auto.setEnabled(!busy && paired);
        now.setEnabled(!busy && paired);
        forget.setEnabled(!busy && paired);
        for (var c : choices.values()) c.setEnabled(!busy);
    }

    private void start(Job task) {
        if (busy) return;
        busy=true;
        controls();
        handler.removeCallbacks(tick);
        state.setText("处理中，请保持前台…");
        WORK.execute(() -> {
            String message;
            String address = null;
            int pending = 0;
            try (SyncStore db = new SyncStore(main.getApplicationContext())) {
                try { message = task.run(db); }
                catch (Transport.Failure e) {
                    if (e.status==401 && db.endpoint()!=null) {
                        db.clear();
                        prefs.edit().clear().apply();
                        handler.post(() -> choices.values().forEach(c -> c.setChecked(false)));
                        message = "电脑拒绝令牌，已清空配对和待发记录，请重新配对";
                    } else message = switch (e.status) {
                        case 409 -> "编号冲突，请核对电脑已有记录或设备绑定";
                        case 400,401,403 -> "请求无效，请检查配对码或事件格式";
                        default -> "电脑响应 HTTP "+e.status+"，请稍后重试";
                    };
                } catch (SSLException e) { message = "证书或安全连接异常，已停止发送，请核对电脑"; }
                catch (IOException e) { message = "连接中断或未发现电脑，请检查网络和接收服务后重试"; }
                catch (InterruptedException e) { message = "已暂停，回到前台可续传"; }
                catch (Exception e) { message = "操作未完成，请检查授权与存储后重试 "+e.getClass().getSimpleName(); }
                String endpoint = db.endpoint();
                if (endpoint!=null) {
                    String[] parts = Transport.parse(endpoint,false);
                    address = parts[1]+":"+parts[2];
                } else prefs.edit().putBoolean("auto",false).apply();
                pending = db.pending();
            } catch (Exception e) { message = "本地安全存储不可用，请检查设备"; }
            boolean connected = address!=null;
            String result = (connected ? "已配对 "+address+" · 待发 "+pending+" 条" : "未配对")+"\n"+message;
            handler.post(() -> {
                paired=connected;
                busy=false;
                if (paired) input.setText("");
                auto.setChecked(enabled());
                controls();
                state.setText(result);
                schedule(initializing ? 1500 : 300000);
                initializing=false;
            });
        });
    }

    private String connect(SyncStore db,String line) throws Exception {
        if (db.endpoint()!=null) return "请先解除旧配对";
        String code;
        try { code = Transport.parse(line,true)[4]; }
        catch (IllegalArgumentException e) { return "配对串格式错误，请重新复制"; }
        String endpoint = line.substring(0,line.lastIndexOf('|'));
        Transport t = new Transport(endpoint);
        if (!active) throw new InterruptedException();
        JSONObject reply = new JSONObject(t.post("devices/pair",null,new JSONObject().put("code",code)
            .put("device",device).put("name","Android").toString()));
        String token = reply.getString("token");
        if (!device.equals(reply.getString("device")) || !token.matches("[A-Za-z0-9_-]{43}"))
            throw new JSONException("pair");
        db.pair(endpoint,token);
        return "请选择同步项目及同步方式";
    }

    private String disconnect(SyncStore db) {
        String result = "已解除配对";
        try {
            String endpoint = db.endpoint();
            new Transport(endpoint).post("devices/unpair",db.token(endpoint),"{}");
        } catch (Exception e) { result = "本机已清除，请在电脑端手动撤销设备"; }
        db.clear();
        prefs.edit().clear().apply();
        handler.post(() -> choices.values().forEach(c -> c.setChecked(false)));
        return result;
    }

    private String sync(SyncStore db) throws Exception {
        String endpoint = db.endpoint();
        if (endpoint==null) return "请重新配对";
        Transport t = new Transport(endpoint);
        String token = db.token(endpoint);
        List<String> categories = new ArrayList<>();
        int skipped=0, failed=0;
        for (String key : choices.keySet()) {
            if (!active) throw new InterruptedException();
            if (!prefs.getBoolean(key,false)) continue;
            if (!main.granted(key)) { skipped++; continue; }
            categories.add(key);
            SyncStore.Batch batch = db.new Batch(key,device);
            try {
                main.collect(key,event -> {
                    if (!active) throw new InterruptedException();
                    batch.add(event);
                });
            } catch (ExecutionException | TimeoutException | SecurityException e) {
                failed++;
            }
            batch.flush();
        }
        int[] counts = new int[3];
        for (String key : categories) {
            db.drain(key,body -> {
                if (!active || !main.granted(key) || !prefs.getBoolean(key,false)) throw new InterruptedException();
                JSONObject reply = new JSONObject(t.post("sync/events",token,body));
                if (!reply.getBoolean("ok")) throw new IOException();
                int n = reply.getInt("inserted"), d = reply.getInt("duplicates"), x = reply.getInt("expired");
                if (n<0 || d<0 || x<0 || n+d+x!=new JSONObject(body).getJSONArray("events").length())
                    throw new IOException();
                counts[0]+=n; counts[1]+=d; counts[2]+=x;
            });
        }
        if (counts[0]+counts[1]+counts[2]==0) {
            if (!active) throw new InterruptedException();
            if (!device.equals(new JSONObject(t.status(token)).getString("device"))) throw new IOException();
        }
        if (categories.isEmpty()) return "电脑在线，请勾选并授权要同步的项目";
        String result = LocalDateTime.now().withNano(0)+" 检查完成\n新增 "+counts[0]+" · 重复 "+counts[1]
            +" · 过期 "+counts[2]+" · 未授权跳过 "+skipped+" 项"
            +(failed>0 ? " · 读取失败 "+failed+" 项，请检查健康服务后重试" : "");
        prefs.edit().putString("last",result).apply();
        return result;
    }
}
