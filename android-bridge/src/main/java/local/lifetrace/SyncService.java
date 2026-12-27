package local.lifetrace;

import android.app.*;
import android.content.*;
import android.content.pm.ServiceInfo;
import android.os.*;
import java.util.ArrayList;

/** A user-confirmed, non-restarting one-hour session. No microphone or Health Connect reads. */
public final class SyncService extends Service {
    private static final String CHANNEL="transfer", STOP="local.lifetrace.STOP";
    private static final int NOTICE=14;
    private static final long HOUR=3600000;
    private static volatile SyncService current;
    private static boolean starting;
    private final Handler handler=new Handler(Looper.getMainLooper());
    private SharedPreferences prefs;
    private NotificationManager manager;
    private long until;
    private String device;
    private ArrayList<String> keys;

    static boolean running() { return starting || current!=null; }
    static void begin(Context context,String device,ArrayList<String> keys) {
        if (running()) return;
        context.startForegroundService(new Intent(context,SyncService.class)
            .putExtra("device",device).putStringArrayListExtra("keys",keys));
        starting=true;
    }
    static void stop() {
        starting=false;
        SyncService session=current;
        if (session!=null) session.finish("后台同步已停止");
    }

    @Override public IBinder onBind(Intent intent) { return null; }
    @Override public int onStartCommand(Intent intent,int flags,int id) {
        prefs=getSharedPreferences("sync",0);
        if (intent==null || STOP.equals(intent.getAction()) || !starting) {
            finish("后台同步已停止");
            return START_NOT_STICKY;
        }
        starting=false;
        device=intent.getStringExtra("device");
        keys=intent.getStringArrayListExtra("keys");
        manager=getSystemService(NotificationManager.class);
        try {
            manager.createNotificationChannel(new NotificationChannel(CHANNEL,"局域网后台同步",NotificationManager.IMPORTANCE_LOW));
            if (!notifications()) {
                finish("请先开启后台同步通知");
                return START_NOT_STICKY;
            }
            startForeground(NOTICE,notice("约每 5 分钟同步，最长 1 小时"),ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } catch (RuntimeException e) {
            finish("后台同步启动失败，请检查通知和系统限制");
            return START_NOT_STICKY;
        }
        current=this;
        until=SystemClock.elapsedRealtime()+HOUR;
        prefs.edit().putString("service","后台同步已开启").apply();
        handler.postDelayed(()->finish("本次后台同步已到时"),HOUR);
        tick();
        return START_NOT_STICKY;
    }
    private boolean notifications() {
        return manager.areNotificationsEnabled() &&
            manager.getNotificationChannel(CHANNEL).getImportance()!=NotificationManager.IMPORTANCE_NONE;
    }
    private Notification notice(String text) {
        PendingIntent stop=PendingIntent.getService(this,1,new Intent(this,SyncService.class).setAction(STOP),
                PendingIntent.FLAG_IMMUTABLE);
        PendingIntent open=PendingIntent.getActivity(this,2,new Intent(this,Main.class)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP|Intent.FLAG_ACTIVITY_SINGLE_TOP),PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this,CHANNEL).setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("LifeTrace 后台同步").setContentText(text).setContentIntent(open)
            .setOnlyAlertOnce(true).setOngoing(true).setVisibility(Notification.VISIBILITY_PRIVATE)
            .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
            .addAction(new Notification.Action.Builder(null,"停止",stop).build()).build();
    }
    private boolean active() { return current==this && SystemClock.elapsedRealtime()<until; }
    private void tick() {
        SyncPanel.WORK.execute(()->{
            String result="本轮完成，等待下次同步";
            boolean end=false;
            try (SyncStore db=new SyncStore(getApplicationContext())) {
                if (!active() || db.endpoint()==null || !notifications()) throw new InterruptedException();
                SyncSource source=new SyncSource(this,device,this::active);
                try {
                    if (keys.stream().noneMatch(k->prefs.getBoolean(k,false) && source.granted(k))) {
                        end=true;
                        result="已无授权项目，后台同步已停止";
                    } else SyncPanel.sync(db,source,prefs,keys,true,n->{});
                } catch (Transport.Failure e) {
                    if (e.status!=401) throw e;
                    db.clear();
                    prefs.edit().clear().apply();
                    end=true;
                    result="令牌失效，配对和队列已清空";
                }
            } catch (InterruptedException e) {
                end=true;
                result="后台同步已停止";
            } catch (Exception e) {
                result="同步未完成，请检查网络和权限，稍后重试";
            }
            String message=result;
            boolean done=end;
            handler.post(()->{
                if (current!=this) return;
                if (done) { finish(message); return; }
                if (!active() || !notifications()) { finish("后台同步已停止"); return; }
                manager.notify(NOTICE,notice(message));
                handler.postDelayed(this::tick,300000);
            });
        });
    }
    private void finish(String message) {
        if (current==this) current=null;
        handler.removeCallbacksAndMessages(null);
        stopForeground(STOP_FOREGROUND_REMOVE);
        stopSelf();
        prefs.edit().putString("service",message).apply();
    }
    public void onTimeout(int startId,int type) { finish("系统已停止后台同步"); }
    @Override public void onDestroy() {
        if (current==this) current=null;
        handler.removeCallbacksAndMessages(null);
        super.onDestroy();
    }
}
