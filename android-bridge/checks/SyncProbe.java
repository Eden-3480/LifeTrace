package local.lifetrace;

import java.io.*;
import java.time.*;
import java.util.UUID;
import java.util.regex.*;

public class SyncProbe {
    static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    static void rejected(String text) {
        try { Transport.parse(text,true); throw new AssertionError(); }
        catch (IllegalArgumentException expected) {}
    }
    public static void main(String[] args) throws Exception {
        String base = "LT12|127.0.0.1|1234|"+"a".repeat(64)+"|"+"b".repeat(32);
        Transport.parse(base,true);
        rejected(base.replace("127","256"));
        rejected(base.replace("1234|","65536|"));
        rejected(base.replace("127","user@127"));
        rejected(base.replace("aa","A"));
        rejected(base+"|foo");
        check(Transport.digest(new byte[0]).equals("e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"));
        if (args.length>0 && args[0].equals("--check")) { System.out.println("parse and SHA-256 OK"); return; }
        if (args.length>0 && args[0].equals("--discover")) { System.out.println(Transport.discover()); return; }
        String line = new BufferedReader(new InputStreamReader(System.in)).readLine().trim();
        String code = Transport.parse(line,true)[4];
        String endpoint = line.substring(0,line.lastIndexOf('|'));
        String device = "android-"+UUID.randomUUID();
        String pair = "{\"code\":\""+code+"\",\"device\":\""+device+"\",\"name\":\"Synthetic Android\"}";
        try {
            new Transport(endpoint.substring(0,endpoint.length()-1)+(endpoint.endsWith("a")?"b":"a"))
                .post("devices/pair",null,"{}");
            throw new AssertionError();
        } catch (javax.net.ssl.SSLException expected) { System.out.println("wrong pin rejected"); }
        Transport t = new Transport(endpoint);
        String response = t.post("devices/pair",null,pair);
        Matcher m = Pattern.compile("\"token\"\\s*:\\s*\"([A-Za-z0-9_.=-]+)\"").matcher(response);
        check(m.find() && response.contains(device));
        String token = m.group(1);
        Instant now = Instant.now().truncatedTo(java.time.temporal.ChronoUnit.SECONDS);
        String body = """
            {"device":"%1$s","events":[
            {"v":1,"kind":"phone","device":"%1$s","source":"android_usage","id":"demo-1","start":"%2$s","end":"%3$s","data":{"app":"demo.local"}},
            {"v":1,"kind":"health","device":"%1$s","source":"health_connect","id":"demo-2","start":"%2$s","end":"%3$s","data":{"metric":"steps","unit":"count","value":42,"origin":"demo.local"}}]}
            """.formatted(device,now.minusSeconds(60),now);
        MediaUpload revokedRecording=null;
        String recordingStart=OffsetDateTime.now().withNano(0).toString();
        try {
            String status = t.status(token);
            check(status.contains(device) && status.contains("\"media_enabled\"")
                    && status.contains("\"server_time\"") && status.contains("\"retention_days\""));
            check(status.contains("\"clock_probe\":1"));
            check(t.post("sync/clock",token,"{\"offset_ms\":400000,\"uncertainty_ms\":600}").contains("\"ok\":true"));
            Thread.sleep(250);
            check(t.post("sync/clock",token,"{\"offset_ms\":400100,\"uncertainty_ms\":650}").contains("\"ok\":true"));
            boolean truncatedAcks=args.length>2 && args[2].equals("--truncated-acks");
            for (String key : new String[]{truncatedAcks?"duplicates":"inserted","duplicates"}) {
                int[] retries={0};
                String result = Transport.retry(()->{},()->t.post("sync/events",token,body),
                    n->retries[0]++,ms->{}).replaceAll("\\s","");
                check(result.endsWith("}") && result.contains("\"ok\":true") && result.contains("\""+key+"\":2"));
                if (retries[0]>0) System.out.println("event acknowledgement recovered");
                System.out.println(key+" 2");
            }
            if (args.length>0 && args[0].equals("--media")) {
                File file=new File(args[1]);
                MediaUpload upload=new MediaUpload(()->new FileInputStream(file),p->{});
                String title="\"Synthetic.wav\"";
                String start=recordingStart;
                try {
                    upload.send(t,token,title,start,p->{ if(p>0 && p<100) throw new InterruptedException(); });
                    throw new AssertionError();
                } catch (InterruptedException expected) {}
                boolean[] resumed={false};
                int[] attempts={0};
                Transport.retry(()->{},()->{
                    attempts[0]++;
                    upload.send(t,token,title,start,p->{
                        if(p>0 && p<100) resumed[0]=true;
                        if(truncatedAcks && attempts[0]>=2 && p>0 && p<100) throw new AssertionError();
                        if(truncatedAcks && attempts[0]==3 && p>0) throw new AssertionError();
                    });
                    return true;
                },n->{},ms->{});
                check(resumed[0] && attempts[0]==(truncatedAcks?3:1));
                upload.send(t,token,title,start,p->{ if(p>0) throw new AssertionError(); });
                System.out.println("media resumed and deduplicated");

                // An opted-in document provider could change a source between preview and send.
                // Use a new synthetic source and mutate the first block after fingerprinting.
                byte[] expectedBytes=java.nio.file.Files.readAllBytes(file.toPath());
                expectedBytes[80]^=1;
                byte[] changed=expectedBytes.clone();
                changed[81]^=1;
                int[] opens={0};
                MediaUpload changedSource=new MediaUpload(()->new ByteArrayInputStream(
                    opens[0]++==0 ? expectedBytes : changed),p->{});
                try {
                    changedSource.send(t,token,title,start,p->{});
                    throw new AssertionError();
                } catch (IOException expected) {
                    check(expected.getMessage().contains("changed since preview"));
                }
                String manifest="{\"sha256\":\""+changedSource.hash+"\",\"size\":"+changedSource.size+
                    ",\"v\":1,\"title\":"+title+",\"start\":\""+start+"\"}";
                check(t.post("media/open",token,manifest).contains("\"offset\":0"));
                changedSource.cancel(t,token);
                try {
                    changedSource.send(t,token,title,start,p->{},()->{throw new InterruptedException();});
                    throw new AssertionError();
                } catch (InterruptedException expected) { check(opens[0]==2); }
                System.out.println("changed source and revoked local send guard blocked");

                revokedRecording=new MediaUpload(()->new ByteArrayInputStream(expectedBytes),p->{});
                try {
                    revokedRecording.send(t,token,title,start,p->{ if(p>0 && p<100) throw new InterruptedException(); });
                    throw new AssertionError();
                } catch (InterruptedException expected) {}
                check(!t.post("media/open",token,manifest).contains("\"offset\":0"));
            }
        } finally { t.post("devices/unpair",token,"{}"); }
        try { t.status(token); throw new AssertionError(); }
        catch (Transport.Failure expected) { check(expected.status==401); }
        try { t.post("sync/events",token,body); throw new AssertionError(); }
        catch (Transport.Failure expected) { check(expected.status==401); }
        try { t.post("sync/clock",token,"{\"offset_ms\":0,\"uncertainty_ms\":500}"); throw new AssertionError(); }
        catch (Transport.Failure expected) { check(expected.status==401); }
        if (revokedRecording!=null) {
            final MediaUpload upload=revokedRecording;
            try {
                Transport.retry(()->{},()->{
                    upload.send(t,token,"\"Synthetic.wav\"",recordingStart,p->{},()->{});
                    return true;
                },n->{throw new AssertionError();},ms->{});
                throw new AssertionError();
            } catch (Transport.Failure expected) { check(expected.status==401); }
            System.out.println("revoked recording cannot resume");
        }
        System.out.println("revoked 401");
    }
}
