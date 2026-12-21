package local.lifetrace.watch;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.media.MediaRecorder;
import android.os.*;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.text.SimpleDateFormat;
import java.util.*;
import local.lifetrace.AudioPanel;

public class Recorder extends Activity {
    private MediaRecorder mic;
    private AudioPanel audio;
    private Button toggle, export;
    private TextView status;
    private File last, current;
    private long since;
    private final Handler handler=new Handler(Looper.getMainLooper());
    private final Runnable timer=new Runnable(){
        public void run(){
            if(mic==null)return;
            long elapsed=(SystemClock.elapsedRealtime()-since)/1000;
            if(elapsed>=600){finishClip();return;}
            status.setText(String.format(Locale.ROOT,"● 录音中 %02d:%02d",elapsed/60,elapsed%60));
            handler.postDelayed(this,500);
        }
    };
    public void onCreate(Bundle b){
        super.onCreate(b);
        ScrollView scroll=new ScrollView(this);
        LinearLayout layout=new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        int pad=(int)(getResources().getDisplayMetrics().density*18);
        layout.setPadding(pad,pad,pad,pad);
        scroll.addView(layout);
        setContentView(scroll);
        status=new TextView(this);
        status.setGravity(Gravity.CENTER);
        status.setTextSize(15);
        status.setText("请先征得同意");
        layout.addView(status);
        toggle=new Button(this);
        toggle.setText("开始录音");
        toggle.setOnClickListener(v->{
            if(mic!=null){finishClip();return;}
            if(checkSelfPermission(Manifest.permission.RECORD_AUDIO)!=0){
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},5);
            }else startClip();
        });
        layout.addView(toggle);
        export=new Button(this);
        export.setText("导出上一段");
        export.setOnClickListener(v->saveCopy());
        layout.addView(export);
        TextView hint=new TextView(this);
        hint.setText("仅前台，最长 10 分钟。离开自动停止。上次录音导出后才能录下一段。");
        hint.setGravity(Gravity.CENTER);
        layout.addView(hint);
        File[] files=getFilesDir().listFiles((dir,name)->name.endsWith(".m4a"));
        if(files!=null && files.length>0){
            Arrays.sort(files);
            last=files[files.length-1];
            status.setText("待导出 "+last.getName());
        }
        audio=new AudioPanel(this,layout,true);
        update();
    }
    public void onRequestPermissionsResult(int request,String[] p,int[] grants){
        super.onRequestPermissionsResult(request,p,grants);
        status.setText(checkSelfPermission(Manifest.permission.RECORD_AUDIO)==0?"已授权，再点开始":"麦克风未授权");
    }
    private void update(){
        audio.setRecording(last);
        toggle.setText(mic==null?"开始录音":"停止并保存");
        toggle.setEnabled(last==null);
        export.setEnabled(last!=null && mic==null);
    }
    private void startClip(){
        String name=new SimpleDateFormat("'Watch_'yyyyMMdd_HHmmss",Locale.ROOT).format(new Date());
        current=new File(getFilesDir(),name+".part");
        try{
            mic=new MediaRecorder();
            mic.setAudioSource(MediaRecorder.AudioSource.MIC);
            mic.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            mic.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            mic.setAudioEncodingBitRate(64000);
            mic.setAudioSamplingRate(44100);
            mic.setOutputFile(current.getAbsolutePath());
            mic.setOnErrorListener((m,what,extra)->{if(mic==m)finishClip();});
            mic.prepare();
            mic.start();
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            since=SystemClock.elapsedRealtime();
            update();
            timer.run();
        }catch(Exception e){
            release();
            current.delete();
            status.setText("启动失败，检查权限或麦克风");
        }
    }
    private void release(){
        handler.removeCallbacks(timer);
        if(mic!=null)mic.release();
        mic=null;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        update();
    }
    private void finishClip(){
        if(mic==null)return;
        try{
            mic.stop();
            File file=new File(getFilesDir(),current.getName().replace(".part",".m4a"));
            if(!current.renameTo(file))throw new IOException();
            last=file;
            status.setText("已保存 "+last.getName());
        }catch(Exception e){
            current.delete();
            status.setText("录音太短或设备异常，未保存");
        }finally{release();}
    }
    protected void onResume(){super.onResume();audio.resume();}
    protected void onPause(){audio.pause();finishClip();super.onPause();}
    private void saveCopy(){
        if(last==null)return;
        try{
            startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE).setType("audio/mp4")
                .putExtra(Intent.EXTRA_TITLE,last.getName()),2);
        }catch(android.content.ActivityNotFoundException e){
            status.setText("缺少文件选择器，录音仍在本机");
        }
    }
    protected void onActivityResult(int request,int result,Intent intent){
        super.onActivityResult(request,result,intent);
        if(result!=RESULT_OK || request!=2 || intent==null || last==null)return;
        try(InputStream in=new FileInputStream(last);
            OutputStream out=getContentResolver().openOutputStream(intent.getData(),"wt")){
            byte[] buf=new byte[16384];
            int n;
            while((n=in.read(buf))!=-1)out.write(buf,0,n);
            out.flush();
        }catch(Exception e){status.setText("导出失败，原件仍在");return;}
        new android.app.AlertDialog.Builder(this).setMessage("导出完成。确认副本可用后，清除应用内原件再录下一段？")
            .setNegativeButton("保留",null).setPositiveButton("清除原件",(d,k)->{
                if(last!=null && last.delete()){
                    last=null;
                    status.setText("可录下一段");
                    update();
                }
            }).show();
    }
}
