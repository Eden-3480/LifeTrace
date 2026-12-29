package local.lifetrace;

import android.app.*;
import android.content.*;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.widget.*;
import java.io.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;

/** Explicit foreground sends. Persist original references only after confirmation. */
public final class AudioPanel {
    private static final ExecutorService WORK=Executors.newSingleThreadExecutor();
    private final Activity host;
    private final Button send, stop, diagnose, retry, discard;
    private final TextView status, backlog;
    private volatile boolean active, cancelled, paused;
    private boolean busy;
    private int pendingCount, confirmed,total;
    private volatile File watchFile;
    private final boolean watch;
    private Button discover, forget, batch, selfCheck, receiptCheck;
    private AlertDialog confirmation;
    private Runnable receiptExpiry;
    private Runnable pairingChanged=()->{};

    public AudioPanel(Activity host,LinearLayout box,boolean watch) {
        this.host=host;
        this.watch=watch;
        if (watch) {
            TextView help=new TextView(host);
            help.setText("配对时，与电脑接入同一可信局域网。在 Windows「设备同步」开启接收，生成手表数字码；在手表发现电脑并核对完整指纹。");
            box.addView(help);
            discover=button(box,"发现并配对电脑",this::discover);
            forget=button(box,"解除手表配对",this::forget);
        }
        diagnose=button(box,"检查电脑连接",this::diagnostics);
        if (watch) selfCheck=button(box,"发送自检摘要",this::offerSelfCheck);
        send=button(box,watch?"发送所选录音至电脑":"选择录音发往电脑（可多选）",this::select);
        backlog=new TextView(host);
        backlog.setText("待传录音：检查中");
        box.addView(backlog);
        retry=button(box,"继续待传录音",this::retryPending);
        receiptCheck=button(box,"逐条核对电脑收件",this::offerReceipts);
        discard=button(box,"清空录音待传列表",this::discardPending);
        stop=button(box,"停止本次发送",() -> {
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
    public void bindPairingChanged(Runnable listener) { pairingChanged=listener; }
    public void resume() { active=true; refreshQueue(); }
    public void pause() {
        active=false;
        if (busy) paused=true;
        if (confirmation!=null) confirmation.dismiss();
        clearReceiptExpiry();
        status.setText("离开前台，收件结果未知；请重新核对。");
    }

    public void refreshQueue() {
        // Refreshing a new page only opens the local store; never initiates a send.
        WORK.execute(()->{
            int count;
            try (SyncStore db=new SyncStore(host.getApplicationContext())) {
                count=count(db);
                db.reconcileAudioGrants();
            } catch (Exception e) { count=-1; }
            int result=count;
            host.runOnUiThread(()->{
                if (!alive()) return;
                showBacklog(result);
            });
        });
    }

    private static int count(SyncStore db) throws Exception {
        AudioQueue queue=db.audioQueue();
        return queue==null ? 0 : queue.entries.size();
    }
    private boolean alive() { return !host.isFinishing() && !host.isDestroyed(); }
    private void showBacklog(int remaining) {
        pendingCount=remaining;
        backlog.setText(remaining<0 ? "待传录音：无法读取列表，请检查存储或手动清空" :
            "待传录音 "+remaining+" 段"+(remaining>0 ? " · 继续前需重新核对并确认" : ""));
        controls(busy);
    }
    private void controls(boolean running) {
        busy=running;
        diagnose.setEnabled(!running);
        send.setEnabled(!running && (!watch || watchFile!=null));
        retry.setVisibility(pendingCount>0 ? android.view.View.VISIBLE : android.view.View.GONE);
        retry.setEnabled(!running && pendingCount>0);
        receiptCheck.setVisibility(pendingCount>0 ? android.view.View.VISIBLE : android.view.View.GONE);
        receiptCheck.setEnabled(!running && pendingCount>0);
        discard.setVisibility(pendingCount!=0 ? android.view.View.VISIBLE : android.view.View.GONE);
        discard.setEnabled(!running && pendingCount!=0);
        stop.setEnabled(running && total>0);
        if (watch) {
            if (batch!=null) batch.setEnabled(!running && watchFile!=null);
            discover.setEnabled(!running);
            forget.setEnabled(!running);
            selfCheck.setEnabled(!running);
        }
    }
    private void statusMessage(String message) {
        host.runOnUiThread(()->{ if (alive()) status.setText(message); });
    }
    private void check() throws InterruptedException {
        if (!active || cancelled || paused || Thread.currentThread().isInterrupted())
            throw new InterruptedException();
    }
    private void clearReceiptExpiry() {
        if (receiptExpiry!=null) status.removeCallbacks(receiptExpiry);
        receiptExpiry=null;
    }
    interface Job { String run(SyncStore db) throws Exception; }
    private void run(Job job) { run(job,0); }
    private void run(Job job,int sending) {
        if (busy || !active || !alive()) return;
        clearReceiptExpiry();
        cancelled=paused=false;
        confirmed=0;
        total=sending;
        controls(true);
        status.setText("处理中，请保持前台…");
        WORK.execute(()->{
            String result;
            int count=-1;
            try (SyncStore db=new SyncStore(host.getApplicationContext())) {
                try {
                    check();
                    result=job.run(db);
                } catch (InterruptedException e) {
                    result=cancelled?"已停止发送":"已暂停或配对已变更";
                } catch (Transport.Failure e) {
                    result=switch(e.status) {
                        case 401 -> "数字码无效或已过期，请在电脑重新生成手表数字码";
                        case 403 -> "请在电脑勾选接收录音原件";
                        case 404 -> "请检查 Windows 和设备应用的版本";
                        case 409 -> "配对或录音信息冲突，请核对后重试";
                        case 503 -> "电脑暂不可接收，请检查接收状态后继续待传录音";
                        case 507 -> "电脑可用空间不足，请释放空间后继续待传录音";
                        case 422 -> "请重新选择并核对原件。文件可能不可读、已改变或格式不支持";
                        default -> "请核对日期、保留期、文件及版本，HTTP "+e.status;
                    };
                } catch (SecurityException e) {
                    result="录音读取授权不可用。请重新选择录音，手机请选择支持持续授权的文件位置";
                } catch (IllegalArgumentException e) {
                    result="仅支持非空 WAV / M4A，单个不超过 32 MiB";
                } catch (java.net.SocketException | java.net.SocketTimeoutException e) {
                    result="无法连接电脑。请检查同一局域网、接收状态和防火墙，再继续待传录音";
                } catch (Exception e) {
                    result="无法读取或连接，请检查权限、网络及配对。未确认录音可重新核对";
                }
                try { count=count(db); } catch (Exception ignored) {}
            } catch (Exception e) { result="本地安全存储不可用，请检查设备"; }
            int remaining=count;
            String message=(total>0?"电脑已确认 "+confirmed+"/"+total+" 段。":"")+result;
            host.runOnUiThread(()->{
                if (!alive()) return;
                busy=false;
                showBacklog(remaining);
                status.setText(active && !paused ? message : "离开前台，收件结果未知；请重新核对。");
                if (active && !paused && message.startsWith("逐条核对（")) {
                    receiptExpiry=()->{
                        if (active && status.getText().toString().equals(message))
                            status.setText("收件状态未知：本次核对已过期，请重新核对。");
                        receiptExpiry=null;
                    };
                    status.postDelayed(receiptExpiry,600000);
                }
            });
        });
    }

    private void discardPending() {
        new AlertDialog.Builder(host).setMessage("清空待传列表？本机原件及电脑已确认的录音不会删除。电脑上未完成的分片仍可在电脑清理。")
            .setNegativeButton("取消",null).setPositiveButton("清空",(d,w)->run(db->{
                db.clearAudioQueue();
                return "待传列表已清空，原件保留";
            })).show();
    }

    private boolean revoke(SyncStore db,String endpoint,String token) throws Exception {
        if (!db.clearIfPair(endpoint,token)) return false;
        if (!watch) host.getSharedPreferences("sync",0).edit().clear().apply();
        host.runOnUiThread(()->{if (alive()) pairingChanged.run();});
        return true;
    }

    static DeviceCheck.Summary checkQueue(SyncStore db,boolean hasLocal,boolean available) {
        try {
            AudioQueue queue=db.audioQueue();
            int queued=queue==null ? 0 : queue.entries.size();
            if (queued==0 && !hasLocal && !available)
                return new DeviceCheck.Summary("not_authorized",null,null);
            return new DeviceCheck.Summary(queued>0 || hasLocal ? "ready" : "empty",
                                           queued,db.audioAwaiting(queue));
        } catch (Exception e) {
            return new DeviceCheck.Summary("read_failed",null,null);
        }
    }

    private void offerSelfCheck() {
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "尚未配对，无法发送摘要";
            String token=db.token(endpoint);
            String address=new Transport(endpoint).address;
            host.runOnUiThread(()->{
                if (!alive() || !active || paused || cancelled) return;
                if (confirmation!=null) confirmation.dismiss();
                AlertDialog dialog=new AlertDialog.Builder(host).setTitle("发送自检摘要？")
                    .setMessage("发送至 "+address+"。只发送录音状态及待传／待确认条数。"
                        +"不读取录音内容，不发送录音、名称、健康数据或地址。")
                    .setNegativeButton("取消",null)
                    .setPositiveButton("同意并发送",(d,w)->run(check->sendSelfCheck(check,endpoint,token))).show();
                confirmation=dialog;
                dialog.setOnDismissListener(d->{if (confirmation==dialog) confirmation=null;});
            });
            return "请核对后确认，取消不会发送";
        });
    }

    private String sendSelfCheck(SyncStore db,String endpoint,String token) throws Exception {
        check();
        if (!db.samePair(endpoint,token)) throw new InterruptedException();
        Transport server=new Transport(endpoint);
        String device=host.getPreferences(0).getString("watch_id",null);
        try {
            JSONObject capability=new JSONObject(server.status(token));
            if (device==null || !device.equals(capability.optString("device")))
                return "设备身份不匹配，自检未发送";
            if (!Integer.valueOf(1).equals(capability.opt("self_check")))
                return "旧版电脑不支持自检摘要。可检查电脑连接和录音接收开关。";
            DeviceCheck.Summary summary=checkQueue(db,watchFile!=null,
                host.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)==0);
            check();
            if (!db.samePair(endpoint,token)) throw new InterruptedException();
            JSONObject result=new JSONObject(server.post("sync/self-check",token,
                DeviceCheck.payload(Map.of("RECORDING",summary))));
            check();
            if (!Boolean.TRUE.equals(result.opt("ok"))) throw new IOException();
            return "已发送一次自检摘要，不计作录音同步成功";
        } catch (Transport.Failure e) {
            if (e.status==401) return "配对已失效。请核对电脑并重新配对。";
            if (e.status==404) return "电脑不支持自检摘要，请核对接收开关和待传队列。";
            throw e;
        }
    }

    private void diagnostics() {
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "尚未配对，请先在电脑开启接收并配对";
            String device=host.getPreferences(0).getString(watch?"watch_id":"device",null);
            check();
            String token=db.token(endpoint);
            try {
                Transport server=new Transport(endpoint);
                JSONObject data=null;
                int reported=0;
                // Explicit tap only. Do not run this from startup or background upload.
                for (int probe=0;probe<2;probe++) {
                    check();
                    if (!db.samePair(endpoint,token)) throw new InterruptedException();
                    long start=System.currentTimeMillis(), tick=System.nanoTime();
                    JSONObject current=new JSONObject(server.status(token));
                    long elapsed=(System.nanoTime()-tick)/1_000_000, end=System.currentTimeMillis();
                    check();
                    if (!db.samePair(endpoint,token)) throw new InterruptedException();
                    if (data==null) data=current;
                    if (device==null || !device.equals(current.optString("device"))) break;
                    if (current.optInt("clock_probe",0)!=1) break;
                    long[] estimate=Transport.clockEstimate(start,end,elapsed,current.optLong("server_time",0));
                    if (estimate!=null) {
                        try {
                            JSONObject sample=new JSONObject().put("offset_ms",estimate[0])
                                .put("uncertainty_ms",estimate[1]);
                            check();
                            if (!db.samePair(endpoint,token)) throw new InterruptedException();
                            JSONObject result=new JSONObject(server.post("sync/clock",token,sample.toString()));
                            if (result.optBoolean("ok")) reported++;
                        } catch (Transport.Failure e) {
                            if (e.status==401) throw e;
                            break; // Old/incompatible server: status check remains useful.
                        } catch (IOException e) { break; }
                    }
                    if (probe==0) Thread.sleep(250);
                }
                check();
                Boolean enabled=data.has("media_enabled") ? data.getBoolean("media_enabled") : null;
                String confirmed=Transport.diagnostics(device,data.getString("device"),enabled,
                    data.optInt("retention_days",0),0,0);
                if (device!=null && device.equals(data.optString("device"))) {
                    confirmed += reported==2 ? "\n已上报两次时钟估计，电脑可核对（不修改记录）" :
                        reported==1 ? "\n仅一次时钟估计已上报，请再次检查" :
                        "\n时钟未知：旧版或网络/设备时钟不适合估计";
                }
                return confirmed;
            } catch (Transport.Failure e) {
                if (e.status==401) {
                    return revoke(db,endpoint,token) ? "配对已失效，已清除对应待传列表，请重新配对" :
                        "配对已变更，请核对当前连接状态";
                }
                return "电脑未能返回状态，请核对版本与接收开关";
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
                    .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/*")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
                    .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true),13);
            } catch (ActivityNotFoundException e) { status.setText("缺少文件选择器"); }
        }
    }
    private static class Item {
        final AudioQueue.Entry entry;
        final MediaUpload file;
        Item(AudioQueue.Entry entry,MediaUpload file) { this.entry=entry; this.file=file; }
    }

    private MediaUpload.Source source(String locator) {
        if (watch) return ()->{
            File dir=host.getFilesDir().getCanonicalFile(), file=new File(dir,locator).getCanonicalFile();
            if (!dir.equals(file.getParentFile()) || !file.isFile()) throw new FileNotFoundException();
            return new FileInputStream(file);
        };
        Uri uri=Uri.parse(locator);
        if (!"content".equals(uri.getScheme())) throw new IllegalArgumentException();
        return ()->{
            InputStream input=host.getContentResolver().openInputStream(uri);
            if (input==null) throw new FileNotFoundException();
            return input;
        };
    }

    private Item prepareItem(String locator,String title) throws Exception {
        if (title==null) throw new IllegalArgumentException();
        MediaUpload file=new MediaUpload(source(locator),p->check());
        String start=MediaUpload.suggest(title,OffsetDateTime.now().withNano(0),ZoneId.systemDefault()).toString();
        return new Item(new AudioQueue.Entry(watch,locator,title,file.hash,file.size,start),file);
    }

    public void selectedFiles(List<File> files) {
        if (!watch) return;
        prepare(files.size(),i->{
            String name=files.get(i).getName();
            return prepareItem(name,name);
        });
    }

    public void selected(Intent data) {
        if (watch) return;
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
            return prepareItem(uri.toString(),title);
        });
    }

    interface Reader { Item get(int i) throws Exception; }
    private void prepare(int count,Reader reader) {
        if (count<1 || count>MediaUpload.LIMIT) { status.setText("每次请选择 1 至 20 段"); return; }
        run(db->{
            String endpoint=db.endpoint();
            if (endpoint==null) return "请先配对电脑";
            String token=db.token(endpoint);
            AudioQueue old=db.audioQueue();
            Map<String,Item> unique=new LinkedHashMap<>();
            for (int i=0;i<count;i++) {
                check();
                statusMessage("检查录音 "+(i+1)+"/"+count);
                Item item=reader.get(i);
                unique.putIfAbsent(item.entry.digest,item);
            }
            int duplicates=count-unique.size();
            String notice=duplicates==0?"":"\n已排除 "+duplicates+" 段相同内容。";
            showPreview(endpoint,token,old,new ArrayList<>(unique.values()),notice);
            return "请核对接收电脑、大小和开始时间";
        });
    }

    private void offerReceipts() {
        run(db->{
            AudioQueue pending=db.audioQueue();
            String endpoint=db.endpoint();
            if (pending==null || pending.entries.isEmpty() || endpoint==null) return "无已配对的待传录音";
            String token=db.token(endpoint);
            if (!pending.binding.equals(AudioQueue.binding(endpoint,token))) return "配对变更，旧待传状态未知";
            List<AudioQueue.Entry> entries=new ArrayList<>();
            for (AudioQueue.Entry entry:pending.entries) if (entry.watch==watch) entries.add(entry);
            if (entries.isEmpty()) return "无待核对录音";
            host.runOnUiThread(()->{
                if (!active || paused || cancelled || !alive()) return;
                if (confirmation!=null) confirmation.dismiss();
                String[] names=entries.stream().map(x->x.title+" · "+x.size+" 字节").toArray(String[]::new);
                boolean[] selected=new boolean[names.length];
                AlertDialog dialog=new AlertDialog.Builder(host).setTitle("核对所选待传文件：仅发送摘要、文件名、大小、开始时间及待传状态")
                    .setMultiChoiceItems(names,selected,(d,i,checked)->selected[i]=checked)
                    .setNegativeButton("取消",null).setPositiveButton("同意查询",(d,w)->{
                        if (!active || paused || cancelled || busy || !alive()) return;
                        List<AudioQueue.Entry> chosen=new ArrayList<>();
                        for (int i=0;i<selected.length;i++) if (selected[i]) chosen.add(entries.get(i));
                        if (chosen.isEmpty()) {status.setText("未选择录音，无查询");return;}
                        run(store->queryReceipts(store,endpoint,token,pending,chosen));
                    }).show();
                confirmation=dialog;
                dialog.setOnDismissListener(d->{if (confirmation==dialog) confirmation=null;});
                dialog.getListView().setContentDescription("仅发送已选录音的摘要、文件名、大小、开始时间与待传状态；不发送录音正文或修改列表");
            });
            return "查询经同意仅发送所选录音的摘要、文件名、大小、开始时间与待传状态；不上传原件、不删除队列。";
        });
    }

    private String queryReceipts(SyncStore db,String endpoint,String token,AudioQueue snapshot,
                                 List<AudioQueue.Entry> entries) throws Exception {
        Transport.Guard guard=()->{
            check();
            if (!db.samePair(endpoint,token)) throw new InterruptedException();
            AudioQueue current=db.audioQueue();
            if (current==null || !current.encode().equals(snapshot.encode())) throw new InterruptedException();
        };
        guard.check();
        Transport server=new Transport(endpoint);
        String capability;
        try { capability=server.status(token); }
        catch (IOException e) { return "收件状态未知：电脑离线、配对失效或安全连接异常；原件与待传列表保留。"; }
        guard.check();
        if (!MediaUpload.receiptSupported(capability))
            return "旧版电脑不支持逐条核对，收件状态未知。可在电脑查原件并继续待传。";
        StringBuilder report=new StringBuilder("逐条核对（本次结果并非持续在线证明；原件和待传列表保留）\n");
        for (AudioQueue.Entry item:entries) {
            guard.check();
            MediaUpload.Receipt result=new MediaUpload.Receipt("unknown",-1);
            boolean changed=false;
            try {
                MediaUpload current=new MediaUpload(source(item.locator),p->check());
                if (item.matches(current)) result=MediaUpload.receipt(server,token,capability,item.digest,item.size,item.title,item.stamp,true,guard);
                else changed=true;
            } catch (Transport.Failure e) {
                if (e.status==401) return "配对已撤销，收件状态未知；保留本机原件，核对配对。";
            } catch (IOException | SecurityException | IllegalArgumentException e) { changed=true; }
            String hint=switch(result.state()) {
                case "missing" -> "缺少分片；继续待传";
                case "partial" -> "分片 "+result.offset()+"/"+item.size+" 字节；继续待传以校验";
                case "received" -> "电脑已完整校验；端侧仍待确认，请继续待传核对最终确认";
                case "conflict" -> "冲突；保留原件及队列，核对日期、大小和原配对，不强行覆盖";
                default -> changed?"未知：核对本机文件、授权和网络":"未知：检查电脑接收、存储、保留期及版本";
            };
            report.append(item.title).append(" · ").append(item.digest.substring(0,12)).append("：").append(hint).append('\n');
        }
        guard.check();
        return report.toString();
    }

    private void retryPending() {
        run(db->{
            AudioQueue pending=db.audioQueue();
            if (pending==null) return "没有待传录音";
            String endpoint=db.endpoint();
            if (endpoint==null) return "尚未配对，请清空旧列表后再重新选择录音";
            String token=db.token(endpoint);
            if (!AudioQueue.binding(endpoint,token).equals(pending.binding))
                return "配对已更改，不能将同一列表发送到新电脑，请重新选择";
            List<Item> valid=new ArrayList<>();
            for (AudioQueue.Entry item:pending.entries) {
                check();
                if (item.watch!=watch) continue;
                try {
                    MediaUpload current=new MediaUpload(source(item.locator),p->check());
                    if (item.matches(current)) valid.add(new Item(item,current));
                } catch (IOException | SecurityException | IllegalArgumentException e) {
                    // Keep the entry until the owner explicitly replaces or discards this queue.
                }
            }
            int unavailable=pending.entries.size()-valid.size();
            if (valid.isEmpty()) return "录音已移位、内容改变或读取授权失效，请重新选择录音";
            String notice=unavailable==0?"":"\n有 "+unavailable+" 段录音变更或已不可读；确认后仅保留下列可验证录音。";
            showPreview(endpoint,token,pending,valid,notice);
            return "请核对待传录音";
        });
    }

    private void showPreview(String endpoint,String token,AudioQueue previous,List<Item> items,String notice) throws Exception {
        Transport server=new Transport(endpoint);
        host.runOnUiThread(()->{
            if (active && !paused && !cancelled && alive())
                preview(endpoint,server,token,previous,items,notice);
        });
    }

    private void preview(String endpoint,Transport server,String token,AudioQueue previous,List<Item> items,String notice) {
        if (confirmation!=null) confirmation.dismiss();
        ScrollView scroll=new ScrollView(host);
        LinearLayout box=new LinearLayout(host);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(24,12,24,12);
        scroll.addView(box);
        long bytes=0;
        for (Item item:items) bytes+=item.entry.size;
        TextView info=new TextView(host);
        info.setText("到 "+server.address+"，共 "+bytes+" 字节\n仅发送已获同意的录音，请保留开始时间的时区。"
            +"\n确认后替换旧待传列表；待传项及读取授权保留到确认完成或手动清空。重新打开应用不会自动发送。"
            +"\n网络中断后最多重试两次。"+notice);
        box.addView(info);
        List<EditText> inputs=new ArrayList<>();
        for (Item item:items) {
            TextView label=new TextView(host);
            label.setText(item.entry.title+"\n"+item.entry.size+" 字节");
            box.addView(label);
            EditText input=new EditText(host);
            input.setSaveEnabled(false);
            input.setText(item.entry.stamp);
            inputs.add(input);
            box.addView(input);
        }
        AlertDialog dialog=new AlertDialog.Builder(host).setTitle("确认发送 "+items.size()+" 段录音")
            .setView(scroll).setNegativeButton("取消",null).setPositiveButton("发送",null).show();
        confirmation=dialog;
        dialog.setOnDismissListener(d->{ if (confirmation==dialog) confirmation=null; });
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v->{
            if (busy || !active || !alive()) return;
            List<AudioQueue.Entry> entries=new ArrayList<>();
            for (int i=0;i<inputs.size();i++) {
                EditText input=inputs.get(i);
                try {
                    entries.add(items.get(i).entry.at(input.getText().toString().trim()));
                } catch (DateTimeException | IllegalArgumentException e) {
                    input.setError("时间格式有误，请保留时区");
                    input.requestFocus();
                    return;
                }
            }
            dialog.dismiss();
            run(db->{
                check();
                AudioQueue queue=AudioQueue.create(endpoint,token,entries);
                db.replaceAudioQueue(endpoint,token,previous==null ? null : previous.id,queue);
                Transport.Guard guard=()->{
                    check();
                    if (!db.samePair(endpoint,token)) throw new InterruptedException();
                };
                try {
                    MediaUpload.serial(items.size(),i->{
                        Item item=items.get(i);
                        AudioQueue.Entry entry=entries.get(i);
                        Transport.retry(guard,()->{
                            db.audioAttempt(endpoint,token,queue.id,entry.digest);
                            try {
                                item.file.send(server,token,JSONObject.quote(entry.title),entry.stamp,p->{
                                    check();
                                    if (p>=0) statusMessage("已确认 "+i+" · 待传 "+(items.size()-i)+" · "+(p==100?"正在校验":p+"%"));
                                },guard);
                            } catch (Transport.Failure e) {
                                if (e.status>=400 && e.status<500 && e.status!=408)
                                    db.audioRejected(queue.id,entry.digest);
                                throw e;
                            }
                            return true;
                        },n->statusMessage("第 "+(i+1)+" 段连接中断，重新核对断点 "+n+"/2"));
                        db.acknowledgeAudio(endpoint,token,queue.id,entry.digest);
                        confirmed++;
                    });
                } catch (Transport.Failure e) {
                    if (e.status!=401) throw e;
                    return revoke(db,endpoint,token) ? "配对已被电脑撤销，已清除相关待传列表，原件保留" :
                        "配对已变更，请核对当前连接状态，原件保留";
                }
                return "原件仍保留在本机";
            },items.size());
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
                input.setHint("10 位数字码");
                input.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(10)});
                if (confirmation!=null) confirmation.dismiss();
                AlertDialog dialog=new AlertDialog.Builder(host).setTitle("核对电脑指纹")
                    .setMessage(t.address+"\n"+t.pin+"\n一致后输入电脑生成的手表数字码（有效期 2 分钟）")
                    .setView(input).setNegativeButton("取消",null).setPositiveButton("配对",null).show();
                confirmation=dialog;
                dialog.setOnDismissListener(d->{ if (confirmation==dialog) confirmation=null; });
                dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v->{
                        if (busy || !active || !alive()) return;
                        String code=input.getText().toString();
                        if (!code.matches("[0-9]{10}")) { input.setError("需要 10 位数字码"); return; }
                        dialog.dismiss();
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
                            return "配对成功。先检查电脑连接；发送录音前请在电脑开启接收录音原件。";
                        });
                    });
            });
            return "请核对电脑指纹";
        });
    }

    private void forget() {
        new AlertDialog.Builder(host).setMessage("解除配对并清空待传列表？原件会保留。").setNegativeButton("取消",null)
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
