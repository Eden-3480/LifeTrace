package local.lifetrace;

import java.io.*;
import java.util.Map;
import java.util.regex.*;

/** Official JVM transport discovers optional behavior and tests the bounded wire format. */
public class SelfCheckProbe {
    public static void main(String[] args) throws Exception {
        String line=new BufferedReader(new InputStreamReader(System.in)).readLine();
        int cut=line.lastIndexOf('|');
        Transport server=new Transport(line.substring(0,cut));
        boolean old="old".equals(args[0]);
        String device=old?"qa-old":"qa-new";
        String paired=server.post("devices/pair",null,"{\"code\":\""+line.substring(cut+1)
            +"\",\"device\":\""+device+"\",\"name\":\"Synthetic Watch\"}");
        Matcher match=Pattern.compile("\"token\":\"([A-Za-z0-9_-]{43})\"").matcher(paired);
        if (!match.find()) throw new AssertionError("missing auth");
        String token=match.group(1), status=server.status(token);
        boolean supports=status.contains("\"self_check\":1");
        if (old==supports) throw new AssertionError("unexpected capability");
        if (!supports) return;  // Existing status works; no new request to legacy server.
        String payload=DeviceCheck.payload(Map.of("RECORDING",new DeviceCheck.Summary("ready",Integer.MAX_VALUE,1)));
        if (!"{\"v\":1,\"sources\":{\"recording\":{\"state\":\"ready\",\"queued\":10000,\"awaiting\":1}}}".equals(payload))
            throw new AssertionError("unbounded or invalid payload");
        String ack=server.post("sync/self-check",token,payload);
        if (!"{\"ok\":true}".equals(ack) || !server.status(token).contains("\"last\":\"\""))
            throw new AssertionError("diagnostic became a sync confirmation");
    }
}
