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

    private final List<byte[]> blocks=new ArrayList<>();

    MediaUpload(Source source, Progress check) throws Exception {
        this.source = source;
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        MessageDigest chunk = MessageDigest.getInstance("SHA-256");
        byte[] buf = new byte[BLOCK];
        int total = 0;
        try (InputStream in = source.open()) {
            while (true) {
                check.report(-1);
                int n=readBlock(in,buf,buf.length);
                if (n==0) break;
                total+=n;
                if (total>MAX) throw new IllegalArgumentException("size");
                sha.update(buf,0,n);
                chunk.update(buf,0,n);
                blocks.add(chunk.digest());
            }
        }
        if (total<1) throw new IllegalArgumentException("empty");
        size=total;
        StringBuilder h = new StringBuilder();
        for (byte b:sha.digest()) h.append(Integer.toHexString(256+(b&255)),1,3);
        hash=h.toString();
    }

    private static int readBlock(InputStream in,byte[] buffer,int count) throws IOException {
        int used=0;
        while (used<count) {
            int n=in.read(buffer,used,count-used);
            if (n<0) break;
            if (n==0) {
                int next=in.read();
                if (next<0) break;
                buffer[used++]=(byte)next;
            } else used+=n;
        }
        return used;
    }

    private void verifyBlock(int pos,byte[] buffer,int count,MessageDigest check) throws IOException {
        check.update(buffer,0,count);
        if (!MessageDigest.isEqual(blocks.get(pos/BLOCK),check.digest()))
            throw new IOException("Recording changed since preview");
    }

    private int offset(String reply) throws IOException {
        Matcher m=Pattern.compile("\"offset\":([0-9]{1,9})").matcher(reply);
        if (!reply.contains("\"ok\":true") || !m.find()) throw new IOException("bad response");
        int pos=Integer.parseInt(m.group(1));
        if (pos>size || (pos<size && pos%BLOCK!=0)) throw new IOException("bad offset");
        return pos;
    }

    record Receipt(String state,int offset) {}
    static boolean receiptSupported(String status) {
        return Pattern.compile("\\\"media_receipt\\\":1(?:,|})").matcher(status).find();
    }
    /** No upload or queue acknowledgement. The optional capability is checked before POST. */
    static Receipt receipt(Transport server,String token,String status,String digest,int size,String title,String stamp,boolean awaiting,
                           Transport.Guard guard) throws Exception {
        if (!receiptSupported(status)) return new Receipt("unknown",-1);
        guard.check();
        String quotedTitle="\""+title.replace("\\","\\\\").replace("\"","\\\"")+"\"";
        String body="{\"v\":1,\"sha256\":\""+digest+"\",\"size\":"+size+
            ",\"title\":"+quotedTitle+",\"start\":\""+stamp+"\",\"awaiting\":"+awaiting+"}";
        String response;
        try { response=server.post("media/receipt",token,body); }
        catch (Transport.Failure e) {
            if (e.status==401) throw e;
            return new Receipt("unknown",-1);
        }
        guard.check();
        Matcher match=Pattern.compile("\\{(?:\\\"offset\\\":([0-9]{1,9}),)?\\\"ok\\\":true,\\\"state\\\":\\\"(missing|partial|received|conflict|unknown)\\\"\\}").matcher(response);
        if (!match.matches()) return new Receipt("unknown",-1);
        String state=match.group(2);
        int offset=match.group(1)==null ? -1 : Integer.parseInt(match.group(1));
        boolean valid=switch(state) {
            case "missing" -> offset==0;
            case "partial" -> offset>0 && offset<=size && (offset==size || offset%BLOCK==0);
            case "received" -> offset==size;
            default -> offset==-1;
        };
        return valid ? new Receipt(state,offset) : new Receipt("unknown",-1);
    }

    void send(Transport server,String token,String quotedTitle,String start,Progress progress) throws Exception {
        send(server,token,quotedTitle,start,progress,()->{});
    }

    void send(Transport server,String token,String quotedTitle,String start,Progress progress,
              Transport.Guard guard) throws Exception {
        String key="{\"sha256\":\""+hash+"\"";
        String manifest=key+",\"size\":"+size+",\"v\":1,\"title\":"+quotedTitle+",\"start\":\""+start+"\"}";
        progress.report(0);
        guard.check();
        String response=server.post("media/open",token,manifest);
        int pos=offset(response);
        if (response.contains("\"done\":true") && pos==size) return;
        try (InputStream in=source.open()) {
            byte[] buf=new byte[BLOCK];
            MessageDigest check=MessageDigest.getInstance("SHA-256");
            for (int skipped=0;skipped<pos;) {
                progress.report(-1);
                int expected=Math.min(pos-skipped,BLOCK);
                int n=readBlock(in,buf,expected);
                if (n!=expected) throw new EOFException();
                verifyBlock(skipped,buf,n,check);
                skipped+=n;
            }
            while (pos<size) {
                progress.report((int)(pos*100L/size));
                int count=Math.min(BLOCK,size-pos);
                if (readBlock(in,buf,count)!=count) throw new EOFException();
                verifyBlock(pos,buf,count,check);
                String content=Base64.getEncoder().encodeToString(count==BLOCK ? buf : Arrays.copyOf(buf,count));
                String body=key+",\"offset\":"+pos+",\"content\":\""+content+"\"}";
                progress.report(-1);
                guard.check();
                if (offset(server.post("media/chunk",token,body))!=pos+count) throw new IOException("bad ack");
                pos+=count;
            }
            if (in.read()!=-1) throw new IOException("source changed");
        }
        progress.report(100);
        guard.check();
        response=server.post("media/finish",token,key+"}");
        if (offset(response)!=size || !response.contains("\"done\":true")) throw new IOException("bad finish");
    }

    void cancel(Transport server, String token) throws IOException {
        server.post("media/cancel",token,"{\"sha256\":\""+hash+"\"}");
    }
}
