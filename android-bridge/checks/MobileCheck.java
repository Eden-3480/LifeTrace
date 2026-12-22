package local.lifetrace;

import java.io.*;
import java.time.*;
import java.util.*;

public class MobileCheck {
    static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    public static void main(String[] args) throws Exception {
        for (boolean selected : new boolean[]{false,true})
            for (boolean allowed : new boolean[]{false,true}) {
                boolean enabled = selected && allowed;
                check(SyncPolicy.mode("USAGE",selected,allowed,true) == (enabled ? SyncPolicy.COLLECT : SyncPolicy.SKIP));
                check(SyncPolicy.mode("STEPS",selected,allowed,true) == (enabled ? SyncPolicy.RETRY : SyncPolicy.SKIP));
                check(SyncPolicy.mode("STEPS",selected,allowed,false) == (enabled ? SyncPolicy.COLLECT : SyncPolicy.SKIP));
            }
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
