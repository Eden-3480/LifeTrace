package local.lifetrace;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.time.*;
import java.util.*;
import java.util.regex.*;

public final class DailyProbe {
    private static final ZoneOffset OFFSET=ZoneOffset.ofHours(8);

    static DailyReceipt.Reply decode(String json) {
        Matcher m=Pattern.compile("\\{\"ok\":true,\"state\":\"([a-z]+)\",\"states\":\\[(.*)\\]\\}").matcher(json);
        if (!m.matches()) throw new AssertionError("not a day reply");
        List<String> values=new ArrayList<>();
        if (!m.group(2).isEmpty()) for (String x:m.group(2).split(",")) {
            if (!x.matches("\"[a-z]+\"")) throw new AssertionError("invalid state");
            values.add(x.substring(1,x.length()-1));
        }
        return new DailyReceipt.Reply(m.group(1),values);
    }

    static DailyReceipt.Stamp stamp(LocalDate day,String device,String id,String app) {
        Instant start=day.atTime(23,58).toInstant(OFFSET), end=start.plusSeconds(5*60);
        return DailyReceipt.fingerprint("phone","android_usage",device,id,start,end,app);
    }

    static void verify(boolean value) { if (!value) throw new AssertionError("unexpected result"); }

    public static void main(String[] args) throws Exception {
        LocalDate day=LocalDate.parse(args[0]);
        boolean legacy=Boolean.parseBoolean(args[1]);
        String device=args[2];
        BufferedReader in=new BufferedReader(new InputStreamReader(System.in,StandardCharsets.UTF_8));
        Transport transport=new Transport(in.readLine());
        String token=in.readLine();
        String status=transport.status(token);
        verify(status.contains("\"device\":\""+device+"\""));
        boolean capable=status.contains("\"day_check\":1");
        verify(capable!=legacy);
        if (!capable) return;
        DailyReceipt.Scope scope=new DailyReceipt.Scope(day,OFFSET,"usage");
        verify(scope.contains(day.atTime(23,58).toInstant(OFFSET),day.plusDays(1).atTime(0,3).toInstant(OFFSET)));
        verify(!scope.contains(day.minusDays(1).atTime(23,58).toInstant(OFFSET),day.atTime(0,3).toInstant(OFFSET)));
        var sleepScope=new DailyReceipt.Scope(day,OFFSET,"sleep");
        verify(sleepScope.contains(day.minusDays(1).atTime(23,58).toInstant(OFFSET),day.atTime(0,3).toInstant(OFFSET)));
        var a=stamp(day,device,"甲/one","甲应用/实验");
        var b=stamp(day,device,"乙/two","乙应用/实验");
        List<DailyReceipt.Stamp> large=new ArrayList<>();
        large.add(a);
        for (int i=0;i<100;i++) large.add(stamp(day,device,"row-"+i,"Synthetic"));
        int[] sent={0};
        try {
            DailyReceipt.verify(scope,large,()->{
                if (sent[0]>0) throw new SecurityException("permission changed");
            },json->{
                sent[0]++;
                return decode(transport.post(DailyReceipt.PATH,token,json));
            });
            throw new AssertionError("permission not checked");
        } catch (SecurityException expected) { verify(sent[0]==1); }
        DailyReceipt.Result plan=DailyReceipt.verify(scope,List.of(a,b),()->{},json->{
            verify(!json.contains("甲") && !json.contains("乙") && !json.contains("health"));
            return decode(Transport.retry(()->{},()->transport.post(DailyReceipt.PATH,token,json),n->{}));
        });
        verify(plan.known() && plan.missing().equals(List.of(b)) && plan.counts().equals(List.of(1,1,0,0,0)));
        String event=String.format(Locale.ROOT,"{\"v\":1,\"kind\":\"phone\",\"source\":\"android_usage\","
            +"\"device\":\"%s\",\"id\":\"乙/two\",\"start\":\"%sT23:58:00+08:00\","
            +"\"end\":\"%sT00:03:00+08:00\",\"data\":{\"app\":\"乙应用/实验\"}}",device,day,day.plusDays(1));
        String json="{\"device\":\""+device+"\",\"events\":["+event+"]}";
        int[] retries={0};
        String response=Transport.retry(()->{},()->transport.post("sync/events",token,json),
            attempt->retries[0]++,millis->{});
        verify(retries[0]==1 && response.contains("\"inserted\":0") && response.contains("\"duplicates\":1"));
        DailyReceipt.Result verified=DailyReceipt.verify(scope,List.of(a,b),()->{},
            body->decode(transport.post(DailyReceipt.PATH,token,body)));
        verify(verified.known() && verified.missing().isEmpty() &&
            verified.counts().equals(List.of(2,0,0,0,0)));
    }
}
