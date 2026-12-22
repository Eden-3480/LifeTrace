package local.lifetrace.watch;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.media.MediaRecorder;
import android.os.*;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.util.*;
import local.lifetrace.AudioPanel;

public class Recorder extends Activity {
    private MediaRecorder mic;
    private AudioPanel audio;
    private Button toggle, export, choose, batch;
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
        choose=new Button(this);
        choose.setOnClickListener(v->{
            File[] files=Clips.list(getFilesDir());
            String[] titles=new String[files.length];
            for (int i=0;i<titles.length;i++) titles[i]=files[i].getName();
            new android.app.AlertDialog.Builder(this).setTitle("选择录音")
                .setItems(titles,(d,i)->{last=files[i];update();}).show();
        });
        layout.addView(choose);
        export=new Button(this);
        export.setText("导出所选录音");
        export.setOnClickListener(v->saveCopy());
        layout.addView(export);
        TextView hint=new TextView(this);
        hint.setText("仅前台，单段最长 10 分钟。离开自动停止。可直接录下一段，原件保留。");
        hint.setGravity(Gravity.CENTER);
        layout.addView(hint);
        batch=new Button(this);
        batch.setText("多选录音发往电脑");
        batch.setOnClickListener(v->{
            File[] files=Clips.list(getFilesDir());
            boolean[] selected=new boolean[files.length];
            String[] names=new String[files.length];
            for (int i=0;i<names.length;i++) names[i]=files[i].getName();
            new android.app.AlertDialog.Builder(this).setTitle("最多 20 段")
                .setMultiChoiceItems(names,selected,(d,i,on)->selected[i]=on)
                .setNegativeButton("取消",null).setPositiveButton("预览",(d,w)->{
                    List<File> chosen=new ArrayList<>();
                    for (int i=0;i<files.length;i++) if (selected[i]) chosen.add(files[i]);
                    audio.selectedFiles(chosen);
                }).show();
        });
        layout.addView(batch);
        audio=new AudioPanel(this,layout,true);
        audio.bindBatch(batch);
        update();
    }
    public void onRequestPermissionsResult(int request,String[] p,int[] grants){
        super.onRequestPermissionsResult(request,p,grants);
        status.setText(checkSelfPermission(Manifest.permission.RECORD_AUDIO)==0?"已授权，再点开始":"麦克风未授权");
    }
    private void update(){
        if(last==null && mic==null){
            File[] files=Clips.list(getFilesDir());
            if(files.length>0)last=files[0];
        }
        choose.setText(last==null?"暂无录音":"切换录音\n"+last.getName());
        choose.setEnabled(last!=null && mic==null);
        audio.setRecording(mic==null?last:null);
        toggle.setText(mic==null?"开始录音":"停止并保存");
        export.setEnabled(last!=null && mic==null);
    }
    private void startClip(){
        current=Clips.next(getFilesDir(),System.currentTimeMillis());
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
            if(file.exists() || !current.renameTo(file))throw new IOException();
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
        new android.app.AlertDialog.Builder(this).setMessage("导出完成。确认副本可用后，清除所选原件？")
            .setNegativeButton("保留",null).setPositiveButton("清除原件",(d,k)->{
                if(last!=null && last.delete()){
                    last=null;
                    status.setText("可录下一段");
                    update();
                }
            }).show();
    }
}
