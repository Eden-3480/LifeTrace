package local.lifetrace;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.cert.*;
import java.util.*;
import javax.net.ssl.*;

final class Transport {
    static final String DISCOVER = "LIFETRACE_DISCOVER_12";
    final String address, pin;
    private final SSLSocketFactory factory;

    static String[] parse(String text, boolean withCode) {
        String[] parts = text.trim().split("\\|", -1);
        if (parts.length != (withCode ? 5 : 4) || !"LT12".equals(parts[0])
                || !parts[1].matches("(?:[0-9]{1,3}\\.){3}[0-9]{1,3}")
                || !parts[2].matches("[1-9][0-9]{0,4}") || Integer.parseInt(parts[2]) > 65535
                || !parts[3].matches("[a-f0-9]{64}")
                || withCode && !parts[4].matches("[A-Za-z0-9_-]{32}"))
            throw new IllegalArgumentException();
        for (String octet : parts[1].split("\\.")) {
            int n = Integer.parseInt(octet);
            if (n > 255 || !Integer.toString(n).equals(octet)) throw new IllegalArgumentException();
        }
        return parts;
    }

    static String discover() throws IOException {
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.setBroadcast(true);
            byte[] request = DISCOVER.getBytes(StandardCharsets.US_ASCII);
            socket.send(new DatagramPacket(request,request.length,InetAddress.getByName("255.255.255.255"),47832));
            long start = System.nanoTime();
            while (System.nanoTime()-start < 3000000000L) {
                socket.setSoTimeout(1000);
                DatagramPacket answer = new DatagramPacket(new byte[256],256);
                try {
                    socket.receive(answer);
                    String reply = new String(answer.getData(),0,answer.getLength(),StandardCharsets.US_ASCII).trim();
                    if (parse(reply,false)[1].equals(answer.getAddress().getHostAddress())) return reply;
                } catch (SocketTimeoutException | IllegalArgumentException ignored) {}
            }
            throw new SocketTimeoutException();
        }
    }

    static String digest(byte[] bytes) {
        try {
            StringBuilder out = new StringBuilder();
            for (byte b : MessageDigest.getInstance("SHA-256").digest(bytes))
                out.append(Integer.toHexString(256+(b&255)),1,3);
            return out.toString();
        } catch (java.security.NoSuchAlgorithmException e) { throw new AssertionError(e); }
    }

    private void verify(X509Certificate cert) throws CertificateException {
        cert.checkValidity();
        if (!pin.equals(digest(cert.getEncoded()))) throw new CertificateException("pin");
    }

    Transport(String endpoint) throws Exception {
        String[] parts = parse(endpoint,false);
        address = parts[1]+":"+parts[2];
        pin = parts[3];
        SSLContext context = SSLContext.getInstance("TLS");
        context.init(null,new TrustManager[]{new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            public void checkClientTrusted(X509Certificate[] chain,String auth) throws CertificateException {
                throw new CertificateException();
            }
            public void checkServerTrusted(X509Certificate[] chain,String auth) throws CertificateException {
                if (chain==null || chain.length==0) throw new CertificateException();
                verify(chain[0]);
            }
        }},null);
        factory = context.getSocketFactory();
    }

    static final class Failure extends IOException {
        final int status;
        Failure(int status) { super("HTTP "+status); this.status = status; }
    }

    interface Guard { void check() throws Exception; }
    interface Work<T> { T run() throws Exception; }
    interface Pause { void sleep(long millis) throws InterruptedException; }
    interface RetryNotice { void show(int attempt); }

    // Retry only idempotent operations. Media restarts at /open to recover a lost ACK.
    static <T> T retry(Guard allowed, Work<T> work, RetryNotice notice) throws Exception {
        return retry(allowed,work,notice,Thread::sleep);
    }
    static <T> T retry(Guard allowed, Work<T> work, RetryNotice notice, Pause pause) throws Exception {
        for (int attempt=0;;attempt++) {
            allowed.check();
            try { return work.run(); }
            catch (IOException e) {
                boolean transientError = e instanceof SocketTimeoutException || e instanceof SocketException
                    || e instanceof UnknownHostException || e instanceof NetworkEOF
                    || (e instanceof Failure http && (http.status==408 || http.status==502
                                                  || http.status==503 || http.status==504));
                if (attempt>=2 || !transientError) throw e;
                notice.show(attempt+1);
                for (int i=0;i<(attempt==0?4:12);i++) {
                    allowed.check();
                    pause.sleep(250);
                }
            }
        }
    }
    private static final class NetworkEOF extends IOException {
        NetworkEOF(IOException cause) { super("Incomplete response",cause); }
    }

    String post(String path,String token,String body) throws IOException {
        return request(path,token,body.getBytes(StandardCharsets.UTF_8));
    }

    String status(String token) throws IOException {
        return request("sync/status",token,null);
    }

    /** Device clock minus server clock, conservatively including timestamp resolution and RTT. */
    static long[] clockEstimate(long before,long after,long elapsedMillis,long serverSeconds) {
        // Reject long round trips, clock adjustments during the request and impossible timestamps.
        if (serverSeconds<=0 || serverSeconds>253402300799L || before<0 || before>253402300799999L ||
            after<before || after-before>5250 || elapsedMillis<0 || elapsedMillis>5000 ||
            Math.abs(after-before-elapsedMillis)>250) return null;
        long low=before-(serverSeconds*1000+999), high=after-serverSeconds*1000;
        long center=low+(high-low)/2, uncertainty=(high-low+1)/2+1;
        if (Math.abs(center)>365L*86400*1000 || uncertainty>3500) return null;
        return new long[]{center,uncertainty};
    }

    static String diagnostics(String expected, String device, Boolean audio, int days, long server, long now) {
        if (expected == null || !expected.equals(device))
            return "设备标识不匹配，请核对配对电脑";
        String message = "电脑连接和配对正常";
        if (audio == null) return message+"\n旧版未报告录音开关，请在电脑核对";
        message += audio ? "\n电脑已允许接收录音" : "\n如需传录音，请在电脑勾选接收原件";
        if (days > 0 && days <= 3650) message += "\n电脑保留最近 "+days+" 天";
        if (server > 0 && (server < now-300 || server > now+300))
            message += "\n两端时钟相差超过 5 分钟，请核对系统时间";
        return message;
    }

    private String request(String path,String token,byte[] bytes) throws IOException {
        if (bytes!=null && bytes.length > 1048576) throw new IOException("size");
        HttpsURLConnection c = (HttpsURLConnection)new URL("https://"+address+"/api/v1/"+path)
            .openConnection(Proxy.NO_PROXY);
        try {
            c.setSSLSocketFactory(factory);
            // The out-of-band certificate identifies the desktop even on a new DHCP address.
            c.setHostnameVerifier((host,session) -> {
                try {
                    verify((X509Certificate)session.getPeerCertificates()[0]);
                    return true;
                } catch (Exception e) { return false; }
            });
            c.setInstanceFollowRedirects(false);
            c.setUseCaches(false);
            c.setConnectTimeout(5000);
            c.setReadTimeout(15000);
            if (token!=null) c.setRequestProperty("Authorization","Bearer "+token);
            if (bytes!=null) {
                c.setRequestMethod("POST");
                c.setRequestProperty("Content-Type","application/json");
                c.setDoOutput(true);
                c.setFixedLengthStreamingMode(bytes.length);
                try (OutputStream out = c.getOutputStream()) { out.write(bytes); }
            } else c.setRequestMethod("GET");
            int status = c.getResponseCode();
            if (status<200 || status>=300) throw new Failure(status);
            int expected = c.getContentLength();
            if (expected>65536) throw new IOException("response");
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[1024];
                for (int n; (n=in.read(buf))!=-1;) {
                    if (out.size()+n>65536) throw new IOException("response");
                    out.write(buf,0,n);
                }
            } catch (IOException e) {
                // Some clients report a truncated fixed-length body as a plain IOException.
                if (out.size()<expected && !(e instanceof SSLException)) throw new NetworkEOF(e);
                throw e;
            }
            if (out.size()<expected) throw new NetworkEOF(null);
            return out.toString("UTF-8");
        } catch (EOFException e) {
            throw new NetworkEOF(e);
        } finally { c.disconnect(); }
    }
}
