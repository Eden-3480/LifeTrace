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
    static final ExecutorService WORK = Executors.newSingleThreadExecutor();
    private final Main main;
    private final String device;
    private final SharedPreferences prefs;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Map<String,CheckBox> choices = new LinkedHashMap<>();
    private final CheckBox auto;
    private final EditText input;
    private final TextView state, backlog;
    private final Button find,pair,now,forget,background,selfCheck;
    private android.app.AlertDialog selfCheckDialog;
    private volatile long diagnosticSession;
    private final TextView backgroundState;
    private volatile boolean active,stopped;
    private String target;
    private Map<String,Integer> pending;
    private boolean busy,paired,initializing=true;
    private final Runnable tick = () -> { if (active && !busy && paired && enabled()) start(this::sync); };
    private boolean enabled() { return prefs.getBoolean("auto",false); }
    private void schedule(long delay) {
        handler.removeCallbacks(tick);
        if (active && enabled() && paired && !busy) handler.postDelayed(tick,delay);
    }
    void resume() {
        active=true;
        prefs.registerOnSharedPreferenceChangeListener(changes);
        refreshBackground();
        initializing=true;
        if (!busy) start(db->prefs.getString("last",""));
        schedule(1500);
    }
    void pairingChanged() {
        SyncService.stop();
        if (!busy && active) start(db->prefs.getString("last",""));
    }
    private final SharedPreferences.OnSharedPreferenceChangeListener changes=(settings,key)->{
        if ("service".equals(key)) {
            refreshBackground();
            if (!busy && active) start(db->settings.getString("last",""));
        }
    };
    private void refreshBackground() {
        String message=prefs.getString("service","后台同步默认关闭");
        if ("后台同步已开启".equals(message)) message="上次后台同步已结束";
        backgroundState.setText(SyncService.running()?"后台同步中 · 新健康记录需前台读取":message);
    }
    void pause() {
        stopped=true;
        active=false;
        diagnosticSession++;
        if (selfCheckDialog!=null) selfCheckDialog.dismiss();
        prefs.unregisterOnSharedPreferenceChangeListener(changes);
        handler.removeCallbacks(tick);
    }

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
        help.setText("\n局域网同步\n电脑和手机接入同一可信局域网。在 Windows「设备同步」开启接收并生成配对码。用系统扫码复制配对串，再粘贴到这里。也可发现电脑，逐字核对指纹后补上一次性码。请勿转发配对串。\n");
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
            c.setOnCheckedChangeListener((v,on) -> {
                if (prefs.getBoolean(key,false)!=on) SyncService.stop();
                prefs.edit().putBoolean(key,on).apply();
                refreshBacklog();
            });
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
        button(box,"查看近期同步检查",this::showHistory);
        selfCheck=button(box,"发送自检摘要",this::offerSelfCheck);
        button(box,"停止事件同步和自动重试",()->{
            stopped=true;
            auto.setChecked(false);
            SyncService.stop();
            handler.removeCallbacks(tick);
            showStop();
        });
        background = button(box,"开启 1 小时后台同步",this::offerBackground);
        button(box,"停止后台同步",()->SyncService.stop());
        backgroundState=new TextView(main);
        box.addView(backgroundState);
        backlog = new TextView(main);
        backlog.setText("待发事件：检查中");
        box.addView(backlog);
        state = new TextView(main);
        state.setTextIsSelectable(true);
        box.addView(state);
        forget = button(box,"解除配对并清空手机队列",() ->
            new android.app.AlertDialog.Builder(main).setMessage("清除待发事件、录音待传列表和配对信息？原件和已导入电脑的记录会保留。")
                .setPositiveButton("解除",(d,w) -> { SyncService.stop(); start(this::disconnect); }).setNegativeButton("取消",null).show());
        start(db -> prefs.getString("last",""));
    }

    private void offerSelfCheck() {
        if (!active || !paired || busy || selfCheckDialog!=null) return;
        long session=diagnosticSession;
        start(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "尚未配对，请先连接电脑";
            String token=db.token(endpoint);
            String address=new Transport(endpoint).address;
            handler.post(()->{
                if (!active || session!=diagnosticSession || main.isFinishing() || main.isDestroyed()) return;
                List<String> categories=new ArrayList<>(choices.keySet());
                categories.add("RECORDING");
                String[] labels=categories.stream().map(k->"RECORDING".equals(k)?"录音待传队列":label(k)).toArray(String[]::new);
                boolean[] accepted=new boolean[categories.size()];
                android.app.AlertDialog dialog=new android.app.AlertDialog.Builder(main)
                    .setTitle("仅发送所选类别状态和计数至 "+address+"？")
                    .setMultiChoiceItems(labels,accepted,(d,i,on)->accepted[i]=on)
                    .setNegativeButton("取消",null).setPositiveButton("同意并发送",(d,w)->{
                        if (!active || session!=diagnosticSession || busy) return;
                        List<String> selected=new ArrayList<>();
                        for (int i=0;i<accepted.length;i++) if (accepted[i]) selected.add(categories.get(i));
                        if (selected.isEmpty()) {state.setText("未同意任何类别，自检未发送");return;}
                        start(check->sendSelfCheck(check,endpoint,token,session,selected));
                    }).show();
                selfCheckDialog=dialog;
                dialog.setOnDismissListener(d->{if (selfCheckDialog==dialog) selfCheckDialog=null;});
                dialog.getListView().setContentDescription("逐类同意，仅发送状态和队列计数；"
                    +"不发送健康数值、应用名、录音或地址。");
            });
            return "逐类核对并确认。仅发送状态及计数，不发送健康数值或原件。";
        });
    }

    private String sendSelfCheck(SyncStore db,String endpoint,String token,long session,List<String> selected)
            throws Exception {
        Transport.Guard activePair=()->{
            if (!active || stopped || diagnosticSession!=session || !db.samePair(endpoint,token))
                throw new InterruptedException();
        };
        activePair.check();
        Transport server=new Transport(endpoint);
        try {
            JSONObject capability=new JSONObject(server.status(token));
            if (!device.equals(capability.optString("device"))) return "设备身份不匹配，自检未发送";
            if (!Integer.valueOf(1).equals(capability.opt("self_check")))
                return "旧版电脑不支持自检摘要。请用「检查电脑连接」并在两端检查队列和权限。";
            Map<String,DeviceCheck.Summary> result=new LinkedHashMap<>();
            SyncSource source=new SyncSource(main,device,()->active && !stopped && session==diagnosticSession);
            Map<String,Integer> queued=db.pendingByCategory();
            for (String key:selected) {
                activePair.check();
                if ("RECORDING".equals(key)) {
                    result.put(key,AudioPanel.checkQueue(db,false,true));
                    continue;
                }
                String read=prefs.getBoolean(key,false) ? source.checkRead(key) : "not_authorized";
                int pending=queued.getOrDefault(key,0);
                Integer awaiting=pending==0 ? Integer.valueOf(0) : db.awaitingByCategory(key);
                result.put(key,new DeviceCheck.Summary(read,pending,awaiting));
            }
            // Entitlement may have changed while a different category was being checked.
            for (String key:selected) if (!"RECORDING".equals(key) &&
                    (!prefs.getBoolean(key,false) || !source.granted(key)))
                result.put(key,new DeviceCheck.Summary("not_authorized",null,null));
            activePair.check();
            JSONObject receipt=new JSONObject(server.post("sync/self-check",token,DeviceCheck.payload(result)));
            activePair.check();
            if (!Boolean.TRUE.equals(receipt.opt("ok"))) throw new IOException();
            return "已发送一次自检摘要。仅反映选定类别，不计作同步成功。";
        } catch (Transport.Failure e) {
            if (e.status==401) return "配对已失效，自检未发送。请核对电脑并重新配对。";
            if (e.status==404) return "电脑不支持自检摘要，请查看两端权限与队列。";
            throw e;
        }
    }

    private static List<String> history(SharedPreferences prefs) {
        List<String> entries=new ArrayList<>();
        try {
            JSONArray previous=new JSONArray(prefs.getString("history","[]"));
            for (int i=Math.max(0,previous.length()-12); i<previous.length(); i++) {
                String value=previous.optString(i,"");
                if (!value.isEmpty() && value.length()<=240) entries.add(value);
            }
        } catch (JSONException ignored) {}
        return entries;
    }

    private void showHistory() {
        List<String> entries=history(prefs);
        Collections.reverse(entries);
        String message=entries.isEmpty()?"尚无已完成的同步检查":String.join("\n\n",entries);
        new android.app.AlertDialog.Builder(main).setTitle("最近完成的同步检查（本机）")
            .setMessage(message+"\n\n仅记录检查时间及确认条数。离线、被拒绝或未完成的请求不能当作成功。")
            .setPositiveButton("关闭",null).show();
    }

    private void showStop() {
        state.setText("自动同步已关闭，等待在途请求结束。未确认的事件保留在队列。");
    }

    private void refreshBacklog() {
        if (pending==null) {
            backlog.setText("待发事件：无法读取本机队列");
            return;
        }
        int total=0, blocked=0;
        SyncSource source=new SyncSource(main,device,()->active);
        for (var entry : pending.entrySet()) {
            String key=entry.getKey();
            int count=entry.getValue();
            total+=count;
            if (!prefs.getBoolean(key,false) || !source.granted(key)) blocked+=count;
        }
        backlog.setText("待发事件 "+total+" 条"+(blocked==0 ? "" : "\n其中 "+blocked
            +" 条未勾选或未授权。检查「选择健康权限」或「使用情况访问权限」，再勾选所需来源。"));
    }

    private void offerBackground() {
        if (SyncService.running()) { backgroundState.setText("已在运行，若要重开请先停止"); return; }
        ArrayList<String> keys=new ArrayList<>();
        List<String> names=new ArrayList<>();
        SyncSource source=new SyncSource(main,device,()->active);
        choices.forEach((key,c)->{
            if (c.isChecked() && source.granted(key)) {
                keys.add(key);
                names.add(c.getText().toString());
            }
        });
        if (keys.isEmpty()) { backgroundState.setText("请先授权并勾选项目"); return; }
        if (main.checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)!=0) {
            backgroundState.setText("请先允许通知，再点开启并确认范围");
            main.requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS},14);
            return;
        }
        new android.app.AlertDialog.Builder(main).setTitle("允许本次后台同步？")
            .setMessage("发送到 "+target+"\n"+String.join("、",names)+
                "\n每轮间隔约 5 分钟，持续最多 1 小时。应用使用记录回看 7 天，健康只重试已入队记录。不含录音。变更勾选会停止，可从通知或本页停止。")
            .setNegativeButton("取消",null).setPositiveButton("开启",(d,w)->{
                try {
                    if (active && paired) SyncService.begin(main,device,keys);
                } catch (RuntimeException e) { backgroundState.setText("无法启动，请检查通知设置和系统限制"); }
            }).show();
    }

    interface Job { String run(SyncStore db) throws Exception; }
    private void controls() {
        pair.setEnabled(!busy && !paired);
        find.setEnabled(!busy && !paired);
        input.setEnabled(!busy && !paired);
        auto.setEnabled(!busy && paired);
        now.setEnabled(!busy && paired);
        background.setEnabled(!busy && paired);
        selfCheck.setEnabled(!busy && paired);
        forget.setEnabled(!busy && paired);
        for (var c : choices.values()) c.setEnabled(!busy);
    }

    private void start(Job task) {
        if (busy) return;
        stopped=false;
        busy=true;
        controls();
        handler.removeCallbacks(tick);
        state.setText("处理中，请保持前台…");
        WORK.execute(() -> {
            String message;
            String address = null;
            Map<String,Integer> queued = null;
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
                        case 400 -> "请核对配对信息、来源数据及日期";
                        case 401 -> "配对码失效，请在电脑重新生成并立即使用";
                        case 403 -> "请求未获允许，请核对电脑接收状态及手机来源权限";
                        case 503 -> "电脑暂不可接收，请检查接收状态和磁盘后重试";
                        case 507 -> "电脑空间不足，请释放空间后重试";
                        default -> "电脑响应 HTTP "+e.status+"，请稍后重试";
                    };
                } catch (SSLException e) { message = "证书或安全连接异常，已停止发送，请核对电脑"; }
                catch (IOException e) { message = "连接中断或未发现电脑，请检查网络和接收服务后重试"; }
                catch (InterruptedException e) { message = "已停止或权限已变更，未确认的事件保留在队列"; }
                catch (Exception e) { message = "操作未完成，请检查授权与存储后重试"; }
                String endpoint = db.endpoint();
                if (endpoint!=null) {
                    String[] parts = Transport.parse(endpoint,false);
                    address = parts[1]+":"+parts[2];
                } else prefs.edit().putBoolean("auto",false).apply();
                queued = db.pendingByCategory();
            } catch (Exception e) { message = "本地安全存储不可用，请检查设备"; }
            String destination=address;
            boolean connected = address!=null;
            Map<String,Integer> snapshot = queued;
            String result = (connected ? "已配对 "+address : "未配对")+"\n"+message;
            handler.post(() -> {
                if (main.isDestroyed() || main.isFinishing()) return;
                if (paired!=connected) main.refreshAudioQueue();
                target=destination;
                paired=connected;
                pending=snapshot;
                refreshBacklog();
                busy=false;
                if (paired) input.setText("");
                else {
                    SyncService.stop();
                    choices.forEach((key,c)->c.setChecked(prefs.getBoolean(key,false)));
                }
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
        return "配对成功。可在录音区检查电脑连接，然后勾选需要的同步项目。";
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
        return sync(db,new SyncSource(main,device,()->active && !stopped),prefs,choices.keySet(),false,
            n->handler.post(()->{ if (active && !stopped) state.setText("连接暂时中断 · 正在重试 "+n+"/2"); }));
    }

    private static String label(String key) {
        return switch (key) {
            case "STEPS" -> "步数";
            case "ACTIVE_CALORIES_BURNED" -> "活动热量";
            case "SLEEP" -> "睡眠";
            case "EXERCISE" -> "运动";
            case "HEART_RATE" -> "心率";
            case "OXYGEN_SATURATION" -> "血氧";
            default -> "应用使用";
        };
    }

    static String sync(SyncStore db,SyncSource source,SharedPreferences prefs,Collection<String> keys,
                       boolean background,Transport.RetryNotice retry) throws Exception {
        String device=source.device;
        String endpoint = db.endpoint();
        if (endpoint==null) return "请重新配对";
        Transport t = new Transport(endpoint);
        String token = db.token(endpoint);
        List<String> categories = new ArrayList<>();
        List<String> skipped=new ArrayList<>(), failed=new ArrayList<>(), empty=new ArrayList<>();
        Transport.Guard active=()->{
            if (!source.active.getAsBoolean() || !db.samePair(endpoint,token)) throw new InterruptedException();
        };
        for (String key : keys) {
            active.check();
            if (!prefs.getBoolean(key,false)) continue;
            SyncPolicy policy=SyncPolicy.mode(key,prefs.getBoolean(key,false),source.granted(key),background);
            if (policy==SyncPolicy.SKIP) { skipped.add(label(key)); continue; }
            categories.add(key);
            if (policy==SyncPolicy.RETRY) continue;
            SyncStore.Batch batch = db.new Batch(key,device,endpoint,token);
            boolean[] any={false};
            boolean completed=false;
            try {
                source.collect(key,event -> {
                    any[0]=true;
                    active.check();
                    SyncPolicy.requireRead(prefs.getBoolean(key,false),source.granted(key));
                    batch.add(event);
                });
                completed=true;
                if (!any[0]) empty.add(label(key));
            } catch (ExecutionException | TimeoutException | SecurityException | SyncSource.Unavailable e) {
                failed.add(label(key));
            }
            // Preserve the existing queue, but do not send this category on a failed read.
            if (SyncPolicy.canFlush(completed,prefs.getBoolean(key,false),source.granted(key))) {
                active.check();
                batch.flush();
            } else {
                categories.remove(key);
                if (completed) skipped.add(label(key));
            }
        }
        String read = (skipped.isEmpty()?"":"\n未授权 · "+String.join("、",skipped)+"，请在手机系统设置核对权限")
            +(failed.isEmpty()?"":"\n读取失败 · "+String.join("、",failed)+"，检查系统服务与权限")
            +(empty.isEmpty()?"":"\n近 7 天读取为空 · "+String.join("、",empty)+"，请核对时间范围与来源写入");
        if (categories.isEmpty()) return (failed.isEmpty()?"没有已授权并勾选的项目":"本次未发送，请检查读取失败的项目")+read;
        int[] counts = new int[3];
        List<String> changed = new ArrayList<>();
        for (String key : categories) {
            try {
                db.drain(key,endpoint,token,(body,attempted) -> {
                    String response=Transport.retry(()->{
                        active.check();
                        SyncPolicy.requireSend(prefs.getBoolean(key,false),source.granted(key));
                    },()->{attempted.check();return t.post("sync/events",token,body);},retry);
                    JSONObject reply = new JSONObject(response);
                    if (!reply.getBoolean("ok")) throw new IOException();
                    int n = reply.getInt("inserted"), d = reply.getInt("duplicates"), x = reply.getInt("expired");
                    if (n<0 || d<0 || x<0 || n+d+x!=new JSONObject(body).getJSONArray("events").length())
                        throw new IOException();
                    counts[0]+=n; counts[1]+=d; counts[2]+=x;
                });
            } catch (SyncPolicy.SendPermissionChanged e) {
                changed.add(label(key));
            }
        }
        if (!changed.isEmpty()) read += "\n发送前权限或勾选已变更 · "+String.join("、",changed)
            +"。未确认记录保留，恢复权限并勾选后可重试。";
        if (changed.size()==categories.size() && counts[0]+counts[1]+counts[2]==0)
            return "本次未发送，待发事件仍在手机"+read;
        if (counts[0]+counts[1]+counts[2]==0) {
            active.check();
            String response=Transport.retry(active,()->t.status(token),retry);
            if (!device.equals(new JSONObject(response).getString("device"))) throw new IOException();
        }
        String result = (background?"后台 · ":"")+LocalDateTime.now().withNano(0)+" 检查完成\n新增 "+counts[0]+" · 重复 "+counts[1]
            +" · 过期 "+counts[2]+" · 已确认 "+(counts[0]+counts[1]+counts[2])+" 条";
        active.check();
        db.whilePaired(endpoint,token,()->{
            List<String> recent=history(prefs);
            recent.add(result);
            if (recent.size()>12) recent.remove(0);
            prefs.edit().putString("last",result).putString("history",new JSONArray(recent).toString()).apply();
        });
        return result+read;
    }
}
