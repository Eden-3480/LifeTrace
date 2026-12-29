package local.lifetrace;

import java.io.*;
import java.time.*;
import java.util.*;

public class MobileCheck {
    static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    public static void main(String[] args) throws Exception {
        check(Transport.diagnostics("a","b",true,30,1,800).contains("不匹配"));
        check(Transport.diagnostics("a","a",null,0,0,800).contains("旧版"));
        check(Transport.diagnostics("a","a",false,30,1,800).contains("时钟"));
        check(Transport.diagnostics("a","a",false,30,800,800).contains("勾选"));
        check(Transport.diagnostics("a","a",true,90,800,800).contains("90 天"));
        check(!Transport.diagnostics("a","a",true,30,800,1100).contains("时钟"));
        for (boolean selected : new boolean[]{false,true})
            for (boolean allowed : new boolean[]{false,true}) {
                boolean enabled = selected && allowed;
                check(SyncPolicy.mode("USAGE",selected,allowed,true) == (enabled ? SyncPolicy.COLLECT : SyncPolicy.SKIP));
                check(SyncPolicy.mode("STEPS",selected,allowed,true) == (enabled ? SyncPolicy.RETRY : SyncPolicy.SKIP));
                check(SyncPolicy.mode("STEPS",selected,allowed,false) == (enabled ? SyncPolicy.COLLECT : SyncPolicy.SKIP));
            }
        int[] calls={0}, waits={0};
        String done=Transport.retry(()->{},()->{
            if (++calls[0]==1) throw new java.net.SocketTimeoutException();
            if (calls[0]==2) throw new Transport.Failure(503);
            return "ack";
        }, n->waits[0]++, ms->{});
        check("ack".equals(done) && calls[0]==3 && waits[0]==2);
        calls[0]=0;
        try {
            Transport.retry(()->{},()->{ calls[0]++; throw new java.net.ConnectException(); },n->{},ms->{});
            throw new AssertionError();
        } catch (java.net.ConnectException expected) { check(calls[0]==3); }
        for (IOException failure : new IOException[]{new javax.net.ssl.SSLHandshakeException("test"),
                new Transport.Failure(401),new Transport.Failure(409),new Transport.Failure(507),new IOException()}) {
            try {
                Transport.retry(()->{},()->{ throw failure; },n->{throw new AssertionError();},ms->{});
                throw new AssertionError();
            } catch (IOException expected) { check(expected==failure); }
        }
        calls[0]=0;
        try {
            Transport.retry(()->{if (calls[0]>0) throw new InterruptedException();},()->{
                calls[0]++; throw new java.net.ConnectException();
            },n->{},ms->{});
            throw new AssertionError();
        } catch (InterruptedException expected) { check(calls[0]==1); }
        String name = "Watch_20261219_030405_1.m4a";
        OffsetDateTime start = OffsetDateTime.parse("2026-12-19T03:04:05Z");
        check(MediaUpload.suggest(name,start.plusDays(1),ZoneOffset.UTC).equals(start));
        check(MediaUpload.suggest("clip.wav",start,ZoneOffset.UTC).equals(start));
        check(MediaUpload.suggest("Watch_20260231_000000.m4a",start,ZoneOffset.UTC).equals(start));
        List<Integer> seen = new ArrayList<>();
        MediaUpload.serial(1,seen::add);
        check(seen.equals(List.of(0)));
        seen.clear();
        try {
            MediaUpload.serial(3,i->{ if (i==1) throw new InterruptedException(); seen.add(i); });
            throw new AssertionError();
        } catch (InterruptedException expected) { check(seen.equals(List.of(0))); }
        try {
            MediaUpload.serial(3,i->{ if (i==1) throw new IOException(); seen.add(i); });
            throw new AssertionError();
        } catch (IOException expected) { check(seen.equals(List.of(0,0))); }
        for (int n : new int[]{0,21}) {
            try { MediaUpload.serial(n,i->{throw new AssertionError();}); throw new AssertionError(); }
            catch (IllegalArgumentException expected) {}
        }
        for (boolean selected:new boolean[]{true,false}) for (boolean granted:new boolean[]{true,false}) {
            try {
                check(!SyncPolicy.canFlush(false,selected,granted));
                check(SyncPolicy.canFlush(true,selected,granted)==(selected && granted));
                SyncPolicy.requireRead(selected,granted);
                check(selected && granted);
            } catch (SecurityException expected) { check(!selected || !granted); }
        }
        checkPermissionChange();
        var cursor=new SyncPolicy.PageCursor();
        check(cursor.advance(11) && cursor.advance(22));
        try { cursor.advance(11); throw new AssertionError(); }
        catch (IllegalArgumentException expected) {}
        check(!cursor.advance(-1));
        var clips=new ArrayList<String>();
        Sessions sessions=new Sessions((app,a,b)->clips.add(app+":"+a+"-"+b));
        sessions.resume("demo","A",1000);
        sessions.resume("demo","A",2000);  // duplicate callback must not erase first boundary
        sessions.pause("demo","A",5000);
        sessions.resume("demo","B",6000);
        sessions.clear();  // device shutdown/screen off, no invented tail
        sessions.pause("demo","B",9000);
        check(clips.equals(List.of("demo:1000-5000")));
        long[] ahead=Transport.clockEstimate(1700000400000L,1700000400200L,200,1700000000L);
        check(ahead!=null && ahead[0]-ahead[1]>300000 && ahead[1]>=500);
        long[] behind=Transport.clockEstimate(1699999599000L,1699999599200L,200,1700000000L);
        check(behind!=null && behind[0]+behind[1]<-300000);
        check(Transport.clockEstimate(1700000000000L,1700000010000L,10000,1700000000L)==null);
        check(Transport.clockEstimate(1700000003000L,1700000000000L,100,1700000000L)==null);
        check(Transport.clockEstimate(1700000000000L,1700000002000L,100,1700000000L)==null);
        check(Transport.clockEstimate(1700000000000L,1700000000100L,100,0)==null);
        checkQueue();
    }

    static void checkPermissionChange() throws Exception {
        boolean[] granted={true};
        int[] requests={0};
        try {
            Transport.retry(()->SyncPolicy.requireSend(true,granted[0]),()->{
                requests[0]++;
                throw new java.net.SocketTimeoutException();
            },n->granted[0]=false,ms->{});
            throw new AssertionError();
        } catch (SyncPolicy.SendPermissionChanged expected) { check(requests[0]==1); }

        // The source is still checked at the next send even if collection succeeded earlier.
        for (String authorized : List.of("HEART_RATE", "USAGE")) {
            check(Transport.retry(()->SyncPolicy.requireSend(true,true),()->authorized,
                n->{throw new AssertionError();},ms->{}).equals(authorized));
        }
        try {
            Transport.retry(()->SyncPolicy.requireSend(false,true),()->{throw new AssertionError();},
                n->{throw new AssertionError();},ms->{});
            throw new AssertionError();
        } catch (SyncPolicy.SendPermissionChanged expected) {}
        granted[0]=true;
        check(Transport.retry(()->SyncPolicy.requireSend(true,granted[0]),()->"ack",
            n->{throw new AssertionError();},ms->{}).equals("ack"));
    }

    static void checkQueue() throws Exception {
        byte[] first={4,6,8}, second={1,3,5};
        MediaUpload one=new MediaUpload(()->new ByteArrayInputStream(first),p->{});
        MediaUpload two=new MediaUpload(()->new ByteArrayInputStream(second),p->{});
        String uri="content://test.example/document/clip%20A";
        String start="2026-12-27T19:36:34+08:00";
        var phone=new AudioQueue.Entry(false,uri,"示例：录音.wav",one.hash,one.size,start);
        var duplicate=new AudioQueue.Entry(false,"content://test.example/document/same","copy.wav",
            one.hash,one.size,start);
        var watch=new AudioQueue.Entry(true,"Watch_20261227_193634.m4a","Watch_20261227_193634.m4a",
            two.hash,two.size,start);
        AudioQueue initial=AudioQueue.create("target A","test token",List.of(phone,duplicate,watch));
        check(initial.entries.size()==2 && initial.entries.get(0)==phone);
        AudioQueue restarted=AudioQueue.decode(initial.encode());
        check(restarted.id.equals(initial.id) && restarted.binding.equals(initial.binding));
        check(!restarted.binding.equals(AudioQueue.binding("target B","test token")));
        check(!restarted.binding.equals(AudioQueue.binding("target A","different token")));
        check(restarted.entries.get(0).locator.equals(uri) && restarted.entries.get(0).stamp.equals(start));
        check(restarted.entries.get(0).matches(one) && !restarted.entries.get(0).matches(two));
        check(restarted.entries.get(1).watch && restarted.entries.get(1).matches(two));
        try { restarted.acknowledge(two.hash); throw new AssertionError(); }
        catch (IllegalStateException expected) {}
        AudioQueue resumed=AudioQueue.decode(restarted.acknowledge(one.hash).encode());
        check(resumed.id.equals(restarted.id) && resumed.entries.size()==1 && resumed.entries.get(0).matches(two));
        check(resumed.acknowledge(two.hash).entries.isEmpty());
        try { AudioQueue.decode("bad format"); throw new AssertionError(); }
        catch (IOException expected) {}
        for (String path:List.of("../Watch_20261227_193634.m4a","file:///private/Watch_20261227_193634.m4a")) {
            try {
                new AudioQueue.Entry(true,path,watch.title,two.hash,two.size,start);
                throw new AssertionError();
            } catch (IllegalArgumentException expected) {}
        }
    }
}
