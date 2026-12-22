package local.lifetrace;

import java.io.*;
import java.security.MessageDigest;
import java.util.*;
import java.time.*;
import java.time.format.*;
import java.util.regex.*;

/** Streaming sender shared by Android, the watch and the desktop integration probe. */
final class MediaUpload {
    static final int BLOCK = 384*1024;
    static final int MAX = 32*1024*1024;
    static final int LIMIT = 20;
    interface Step { void run(int index) throws Exception; }
    static void serial(int count, Step send) throws Exception {
        if (count<1 || count>LIMIT) throw new IllegalArgumentException("count");
        for (int i=0;i<count;i++) send.run(i);
    }
    static OffsetDateTime suggest(String title,OffsetDateTime fallback,ZoneId zone) {
        if (!title.matches("Watch_[0-9]{8}_[0-9]{6}(_[0-9]+)?\\.(?i:m4a|wav)")) return fallback;
        try {
            return LocalDateTime.parse(title.substring(6,21),DateTimeFormatter
                .ofPattern("uuuuMMdd_HHmmss",Locale.ROOT).withResolverStyle(ResolverStyle.STRICT))
                .atZone(zone).toOffsetDateTime();
        } catch (DateTimeException ignored) { return fallback; }
    }
    interface Source { InputStream open() throws IOException; }
    interface Progress { void report(int percent) throws InterruptedException; }
    final Source source;
    final int size;
    final String hash;

    MediaUpload(Source source, Progress check) throws Exception {
        this.source = source;
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        byte[] buf = new byte[65536];
        int total = 0;
        try (InputStream in = source.open()) {
            for (int n; (n=in.read(buf))!=-1;) {
                check.report(-1);
                total+=n;
                if (total>MAX) throw new IllegalArgumentException("size");
                sha.update(buf,0,n);
            }
        }
        if (total<1) throw new IllegalArgumentException("empty");
        size=total;
        StringBuilder h = new StringBuilder();
        for (byte b:sha.digest()) h.append(Integer.toHexString(256+(b&255)),1,3);
        hash=h.toString();
    }

    private int offset(String reply) throws IOException {
        Matcher m=Pattern.compile("\"offset\":([0-9]{1,9})").matcher(reply);
        if (!reply.contains("\"ok\":true") || !m.find()) throw new IOException("bad response");
        int pos=Integer.parseInt(m.group(1));
        if (pos>size || (pos<size && pos%BLOCK!=0)) throw new IOException("bad offset");
        return pos;
    }

    void send(Transport server,String token,String quotedTitle,String start,Progress progress) throws Exception {
        String key="{\"sha256\":\""+hash+"\"";
        String manifest=key+",\"size\":"+size+",\"v\":1,\"title\":"+quotedTitle+",\"start\":\""+start+"\"}";
        progress.report(0);
        String response=server.post("media/open",token,manifest);
        int pos=offset(response);
        if (response.contains("\"done\":true") && pos==size) return;
        try (InputStream in=source.open()) {
            byte[] buf=new byte[BLOCK];
            for (int skipped=0;skipped<pos;) {
                progress.report(-1);
                int n=in.read(buf,0,Math.min(pos-skipped,BLOCK));
                if (n<0) throw new EOFException();
                skipped+=n;
            }
            while (pos<size) {
                progress.report((int)(pos*100L/size));
                int count=Math.min(BLOCK,size-pos);
                for (int used=0;used<count;) {
                    int n=in.read(buf,used,count-used);
                    if (n<0) throw new EOFException();
                    used+=n;
                }
                String content=Base64.getEncoder().encodeToString(count==BLOCK ? buf : Arrays.copyOf(buf,count));
                String body=key+",\"offset\":"+pos+",\"content\":\""+content+"\"}";
                progress.report(-1);
                if (offset(server.post("media/chunk",token,body))!=pos+count) throw new IOException("bad ack");
                pos+=count;
            }
            if (in.read()!=-1) throw new IOException("source changed");
        }
        progress.report(100);
        response=server.post("media/finish",token,key+"}");
        if (offset(response)!=size || !response.contains("\"done\":true")) throw new IOException("bad finish");
    }

    void cancel(Transport server, String token) throws IOException {
        server.post("media/cancel",token,"{\"sha256\":\""+hash+"\"}");
    }
}
