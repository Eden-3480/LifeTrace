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
    }
}
