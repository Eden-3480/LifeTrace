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

/** One user-selected recording per confirmation. No background service or directory access. */
public final class AudioPanel {
    private final Activity host;
    private final Button send, stop;
    private final TextView status;
    private volatile boolean active, cancelled;
    private boolean busy;
    private File watchFile;
    private final boolean watch;
    private Button discover, forget;

    public AudioPanel(Activity host,LinearLayout box,boolean watch) {
        this.host=host;
        this.watch=watch;
        if (watch) {
            discover=button(box,"发现并配对电脑",this::discover);
            forget=button(box,"解除手表配对",this::forget);
        }
        send=button(box,watch?"发送所选录音至电脑":"选择一段录音发往已配对电脑",this::select);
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
    public void setRecording(File file) {
        watchFile=file;
        controls(busy);
    }
    public void resume() { active=true; }
    public void pause() { active=false; }
    private void controls(boolean running) {
        busy=running;
        send.setEnabled(!running && (!watch || watchFile!=null));
        stop.setEnabled(running);
        if (watch) {
            discover.setEnabled(!running);
            forget.setEnabled(!running);
        }
    }
    private void statusMessage(String message) { host.runOnUiThread(()->status.setText(message)); }
    private void check() throws InterruptedException {
        if (!active || cancelled) throw new InterruptedException();
    }
    interface Job { String run(SyncStore db) throws Exception; }
    private void run(Job job) {
        if (busy) return;
        controls(true);
        cancelled=false;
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
            String message=result;
            host.runOnUiThread(()->{ controls(false); status.setText(message); });
        },"Recording transfer").start();
    }

    private void select() {
        if (watch) {
            File file=watchFile;
            if(file!=null) prepare(()->new FileInputStream(file),file.getName());
        } else {
            try {
                host.startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*"),13);
            } catch (ActivityNotFoundException e) { status.setText("缺少文件选择器"); }
        }
    }
    public void selected(Uri uri) {
        run(db->{
            String title=null;
            try (Cursor c=host.getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
                if (c!=null && c.moveToFirst()) title=c.getString(0);
            }
            return preview(db,()->host.getContentResolver().openInputStream(uri),title);
        });
    }

    private void prepare(MediaUpload.Source source,String name) {
        run(db->preview(db,source,name));
    }
    private String preview(SyncStore db,MediaUpload.Source source,String title) throws Exception {
        String endpoint=db.endpoint();
        if (endpoint==null) return "请先配对电脑";
        if (title==null || title.length()>180 || !title.toLowerCase(Locale.ROOT).matches(".+\\.(wav|m4a)")
                || title.contains("/") || title.contains("\\") || title.contains(":")) throw new IllegalArgumentException();
        MediaUpload file=new MediaUpload(source,p->check());
        Transport server=new Transport(endpoint);
        OffsetDateTime start=OffsetDateTime.now().withNano(0);
        try {
            LocalDateTime parsed=LocalDateTime.parse(title.substring(0,title.length()-4).replaceFirst("^(Watch_[0-9]{8}_[0-9]{6})_[0-9]+$","$1"),
                DateTimeFormatter.ofPattern("'Watch_'yyyyMMdd_HHmmss",Locale.ROOT));
            start=parsed.atZone(ZoneId.systemDefault()).toOffsetDateTime();
        } catch (DateTimeException ignored) {}
        String suggested=start.toString();
        host.runOnUiThread(()->{
            if (!active || cancelled || host.isFinishing() || host.isDestroyed()) return;
            EditText input=new EditText(host);
            input.setText(suggested);
            new AlertDialog.Builder(host).setTitle("确认发送 1 段录音")
                .setMessage(title+"\n"+file.size+" 字节\n到 "+server.address+
                    "\n仅发送已获同意的录音。请校正开始时间，未识别时默认为现在。")
                .setView(input).setNegativeButton("取消",null)
                .setPositiveButton("发送",(d,w)->{
                    try {
                        String stamp=OffsetDateTime.parse(input.getText().toString().trim()).withNano(0).toString();
                        run(store->{
                            if (!endpoint.equals(store.endpoint())) return "配对已更改，请重新选择";
                            String token=store.token(endpoint);
                            try {
                                file.send(server,token,JSONObject.quote(title),stamp,p->{
                                    check();
                                    if(p>=0) statusMessage(p==100?"正在校验":"录音发送 "+p+"%");
                                });
                            } catch (InterruptedException e) {
                                if (cancelled && active) {
                                    file.cancel(server,token);
                                    return "已取消并清理本次分片";
                                }
                                throw e;
                            }
                            return "电脑已确认接收，原件仍保留在本机";
                        });
                    } catch (DateTimeException e) { status.setText("时间格式有误，请重新选择并保留时区"); }
                }).show();
        });
        return "请核对接收电脑、大小和开始时间";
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
                return ok?"已解除配对":"手表已清除配对，请在电脑上撤销设备";
            })).show();
    }
}
