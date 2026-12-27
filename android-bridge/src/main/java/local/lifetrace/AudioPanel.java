package local.lifetrace;

import android.app.*;
import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.widget.*;
import java.io.*;
import java.time.*;
import java.time.format.*;
import java.util.*;
import org.json.JSONObject;

/** Only explicitly confirmed recordings in a foreground session. No background service or directory access. */
public final class AudioPanel {
    private final Activity host;
    private final Button send, stop, diagnose, retry;
    // User-approved batch only. Avoid persisting locations or tokens across sessions.
    private volatile List<Item> pending=Collections.emptyList();
    private String pairedWith;
    private final TextView status;
    private volatile boolean active, cancelled, paused;
    private boolean busy;
    private int confirmed,total;
    private File watchFile;
    private final boolean watch;
    private Button discover, forget, batch;

    public AudioPanel(Activity host,LinearLayout box,boolean watch) {
        this.host=host;
        this.watch=watch;
        if (watch) {
            discover=button(box,"发现并配对电脑",this::discover);
            forget=button(box,"解除手表配对",this::forget);
        }
        diagnose=button(box,"检查电脑连接",this::diagnostics);
        send=button(box,watch?"发送所选录音至电脑":"选择录音发往电脑（可多选）",this::select);
        retry=button(box,"继续未确认录音",this::retryPending);
        stop=button(box,"取消本次发送",() -> {
            cancelled=true;
            statusMessage("正在停止，请等待当前请求结束");
        });
        status=new TextView(host);
        status.setText("仅发送已获同意的录音。电脑需勾选接收原件。");
        box.addView(status);
        controls(false);
    }

    private Button button(LinearLayout box,String name,Runnable job) {
        Button b=new Button(host);
        b.setText(name);
        b.setOnClickListener(v->job.run());
        box.addView(b);
        return b;
    }
    public void bindBatch(Button button) { batch=button; controls(busy); }
    public void setRecording(File file) {
        watchFile=file;
        controls(busy);
    }
    public void resume() { active=true; }
    public void pause() { active=false; if (busy) paused=true; }
    private void controls(boolean running) {
        busy=running;
        diagnose.setEnabled(!running);
        send.setEnabled(!running && (!watch || watchFile!=null));
        retry.setVisibility(pending.isEmpty()?android.view.View.GONE:android.view.View.VISIBLE);
        retry.setEnabled(!running && !pending.isEmpty());
        retry.setText("继续未确认录音（"+pending.size()+" 段）");
        stop.setEnabled(running);
        if (watch) {
            if (batch!=null) batch.setEnabled(!running && watchFile!=null);
            discover.setEnabled(!running);
            forget.setEnabled(!running);
        }
    }
    private void statusMessage(String message) { host.runOnUiThread(()->status.setText(message)); }
    private void check() throws InterruptedException {
        if (!active || cancelled || paused) throw new InterruptedException();
    }
    interface Job { String run(SyncStore db) throws Exception; }
    private void run(Job job) {
        if (busy) return;
        controls(true);
        cancelled=paused=false;
        confirmed=total=0;
        status.setText("处理中，请保持前台…");
        new Thread(()->{
            String result;
            try (SyncStore db=new SyncStore(host.getApplicationContext())) {
                result=job.run(db);
            } catch (InterruptedException e) {
                result=cancelled?"已停止，可在电脑清理残留分片":"已暂停，重新选择同一文件可续传";
            } catch (Transport.Failure e) {
                result=switch(e.status) {
                    case 401 -> "配对码或令牌失效，请检查配对";
                    case 403 -> "请在电脑勾选接收录音原件";
                    case 404 -> "请更新 Windows 至 1.3";
                    case 409 -> "配对或录音信息冲突，请核对后重试";
                    case 507 -> "电脑可用空间不足";
                    case 422 -> "文件损坏、内容改变或格式不支持";
                    default -> "请核对日期、保留期、文件及版本，HTTP "+e.status;
                };
            } catch (IllegalArgumentException e) { result="仅支持非空 WAV / M4A，单个不超过 32 MiB"; }
            catch (Exception e) { result="无法读取或连接，请检查权限、网络及配对，重选同一文件可续传"; }
            if (cancelled && total>0) pending=Collections.emptyList();
            String message=(total>0?"电脑已确认 "+confirmed+"/"+total+" 段。":"")+result
                +(pending.isEmpty()?"":"\n待确认 "+pending.size()+" 段，点击继续可重新核对");
            host.runOnUiThread(()->{ controls(false); status.setText(message); });
        },"Recording transfer").start();
    }

    private void diagnostics() {
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "尚未配对，请先在电脑开启接收并配对";
            String device=host.getPreferences(0).getString(watch?"watch_id":"device",null);
            check();
            try {
                JSONObject data=new JSONObject(new Transport(endpoint).status(db.token(endpoint)));
                check();
                Boolean enabled=data.has("media_enabled") ? data.getBoolean("media_enabled") : null;
                return Transport.diagnostics(device,data.getString("device"),enabled,
                    data.optInt("retention_days",0),data.optLong("server_time",0),System.currentTimeMillis()/1000);
            } catch (Transport.Failure e) {
                return e.status==401 ? "配对已失效，请先核对电脑端的设备列表" : "电脑未能返回状态，请核对版本与接收开关";
            } catch (javax.net.ssl.SSLException e) {
                return "安全连接失败，请核对系统时间、电脑指纹和配对信息";
            } catch (IOException e) {
                return "无法连接，请检查同一局域网、电脑地址、接收开关与防火墙";
            }
        });
    }

    private void select() {
        if (watch) {
            File file=watchFile;
            if(file!=null) selectedFiles(Collections.singletonList(file));
        } else {
            try {
                host.startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*").putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true),13);
            } catch (ActivityNotFoundException e) { status.setText("缺少文件选择器"); }
        }
    }
    private static class Item {
        final String title;
        final MediaUpload file;
        String stamp;
        Item(String title,MediaUpload.Source source,MediaUpload.Progress check) throws Exception {
            if (title==null || title.length()>180 || !title.toLowerCase(Locale.ROOT).matches(".+\\.(wav|m4a)")
                    || title.contains("/") || title.contains("\\") || title.contains(":")) throw new IllegalArgumentException();
            this.title=title;
            file=new MediaUpload(source,check);
            stamp=MediaUpload.suggest(title,OffsetDateTime.now().withNano(0),ZoneId.systemDefault()).toString();
        }
    }
    public void selectedFiles(List<File> files) {
        prepare(files.size(),i->{
            File file=files.get(i);
            return new Item(file.getName(),()->new FileInputStream(file),p->check());
        });
    }
    public void selected(Intent data) {
        Set<Uri> unique=new LinkedHashSet<>();
        if (data.getData()!=null) unique.add(data.getData());
        ClipData clips=data.getClipData();
        if (clips!=null) for (int i=0;i<clips.getItemCount();i++) unique.add(clips.getItemAt(i).getUri());
        List<Uri> uris=new ArrayList<>(unique);
        prepare(uris.size(),i->{
            Uri uri=uris.get(i);
            if (uri==null || !"content".equals(uri.getScheme())) throw new IllegalArgumentException();
            String title=null;
            try (Cursor c=host.getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
                if (c!=null && c.moveToFirst()) title=c.getString(0);
            }
            return new Item(title,()->host.getContentResolver().openInputStream(uri),p->check());
        });
    }
    interface Reader { Item get(int i) throws Exception; }
    private void prepare(int count,Reader reader) {
        if (count<1 || count>MediaUpload.LIMIT) { status.setText("每次请选择 1 至 20 段"); return; }
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "请先配对电脑";
            Transport server=new Transport(endpoint);
            String token=db.token(endpoint);
            List<Item> items=new ArrayList<>();
            for (int i=0;i<count;i++) {
                check();
                statusMessage("检查录音 "+(i+1)+"/"+count);
                items.add(reader.get(i));
            }
            host.runOnUiThread(()->{
                if (active && !paused && !cancelled && !host.isFinishing() && !host.isDestroyed())
                    preview(endpoint,server,token,items);
            });
            return "请核对接收电脑、大小和开始时间";
        });
    }
    private static String identity(String token) {
        return Transport.digest(token.getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }
    private void retryPending() {
        List<Item> items=pending;
        if (items.isEmpty()) return;
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null || !identity(db.token(endpoint)).equals(pairedWith)) {
                pending=Collections.emptyList();
                return "配对已更改，请重新选择录音";
            }
            Transport server=new Transport(endpoint);
            String token=db.token(endpoint);
            for (Item item:items) {
                check();
                MediaUpload current=new MediaUpload(item.file.source,p->check());
                if (!current.hash.equals(item.file.hash)) {
                    pending=Collections.emptyList();
                    return "录音已更改，请重新选择并核对";
                }
            }
            check();
            host.runOnUiThread(()->{
                if (active && !paused && !cancelled && !host.isFinishing() && !host.isDestroyed())
                    preview(endpoint,server,token,items);
            });
            return "请核对未确认的录音";
        });
    }
    private void preview(String endpoint,Transport server,String token,List<Item> items) {
        ScrollView scroll=new ScrollView(host);
        LinearLayout box=new LinearLayout(host);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(24,12,24,12);
        scroll.addView(box);
        long bytes=0;
        for (Item item:items) bytes+=item.file.size;
        TextView info=new TextView(host);
        info.setText("到 "+server.address+"，共 "+bytes+" 字节\n网络中断后最多重试两次。确认新批次会替换本页待传列表。仅发送已获同意的录音。请校正每段开始时间，未识别时默认为现在。");
        box.addView(info);
        List<EditText> inputs=new ArrayList<>();
        for (Item item:items) {
            TextView label=new TextView(host);
            label.setText(item.title+"\n"+item.file.size+" 字节");
            box.addView(label);
            EditText input=new EditText(host);
            input.setSaveEnabled(false);
            input.setText(item.stamp);
            inputs.add(input);
            box.addView(input);
        }
        AlertDialog dialog=new AlertDialog.Builder(host).setTitle("确认发送 "+items.size()+" 段录音")
            .setView(scroll).setNegativeButton("取消",null).setPositiveButton("发送",null).show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v->{
            for (int i=0;i<inputs.size();i++) {
                EditText input=inputs.get(i);
                try {
                    items.get(i).stamp=OffsetDateTime.parse(input.getText().toString().trim()).withNano(0).toString();
                } catch (DateTimeException e) {
                    input.setError("时间格式有误，请保留时区");
                    input.requestFocus();
                    return;
                }
            }
            dialog.dismiss();
            run(db->{
                if (!endpoint.equals(db.endpoint()) || !token.equals(db.token(endpoint))) return "配对已更改，请重新选择";
                pairedWith=identity(token);
                pending=new ArrayList<>(items);
                total=items.size();
                MediaUpload.serial(total,i->{
                    check();
                    Item item=items.get(i);
                    try {
                        Transport.retry(()->{
                            check();
                            if (!endpoint.equals(db.endpoint()) || !token.equals(db.token(endpoint)))
                                throw new InterruptedException();
                        },()->{
                            item.file.send(server,token,JSONObject.quote(item.title),item.stamp,p->{
                                check();
                                if (p>=0) statusMessage("已确认 "+i+" · 待传 "+(total-i)+" · "+(p==100?"正在校验":p+"%"));
                            });
                            return true;
                        },n->statusMessage("第 "+(i+1)+" 段连接中断，重新核对断点 "+n+"/2"));
                        confirmed++;
                        pending=new ArrayList<>(items.subList(confirmed,total));
                    } catch (InterruptedException e) {
                        if (cancelled && active && !paused) item.file.cancel(server,token);
                        throw e;
                    }
                });
                return "原件仍保留在本机";
            });
        });
    }

    private void discover() {
        run(db->{
            if (db.endpoint()!=null) return "已配对 "+new Transport(db.endpoint()).address;
            String endpoint=Transport.discover();
            Transport t=new Transport(endpoint);
            host.runOnUiThread(()->{
                if (!active || cancelled || host.isFinishing() || host.isDestroyed()) return;
                EditText input=new EditText(host);
                input.setSaveEnabled(false);
                input.setInputType(android.text.InputType.TYPE_CLASS_NUMBER);
                new AlertDialog.Builder(host).setTitle("核对电脑指纹")
                    .setMessage(t.address+"\n"+t.pin+"\n一致后输入电脑生成的手表数字码")
                    .setView(input).setNegativeButton("取消",null).setPositiveButton("配对",(d,w)->{
                        String code=input.getText().toString();
                        if (!code.matches("[0-9]{10}")) { status.setText("需要 10 位数字码"); return; }
                        run(store->{
                            check();
                            String device=host.getPreferences(0).getString("watch_id",null);
                            if (device==null) {
                                device="watch-"+UUID.randomUUID();
                                host.getPreferences(0).edit().putString("watch_id",device).apply();
                            }
                            String body=new JSONObject().put("device",device).put("name","Watch").put("code",code).toString();
                            JSONObject reply=new JSONObject(t.post("devices/pair",null,body));
                            String token=reply.getString("token");
                            if (!token.matches("[A-Za-z0-9_-]{43}") || !device.equals(reply.getString("device")))
                                throw new IOException();
                            store.pair(endpoint,token);
                            return "配对成功 "+t.address;
                        });
                    }).show();
            });
            return "请核对电脑指纹";
        });
    }

    private void forget() {
        new AlertDialog.Builder(host).setMessage("解除配对？录音会保留。").setNegativeButton("取消",null)
            .setPositiveButton("解除",(d,w)->run(db->{
                String endpoint=db.endpoint();
                if (endpoint==null) return "未配对";
                boolean ok=false;
                try {
                    new Transport(endpoint).post("devices/unpair",db.token(endpoint),"{}");
                    ok=true;
                } catch (Exception ignored) {}
                db.clear();
                pending=Collections.emptyList();
                return ok?"已解除配对":"手表已清除配对，请在电脑上撤销设备";
            })).show();
    }
}
