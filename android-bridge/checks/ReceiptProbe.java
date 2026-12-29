package local.lifetrace;
import java.io.*;
import java.util.regex.*;

/** Shared production Java receipt path over actual pinned TLS. */
public class ReceiptProbe {
    public static void main(String[] args) throws Exception {
        String line=new BufferedReader(new InputStreamReader(System.in)).readLine();
        int i=line.lastIndexOf('|');
        Transport server=new Transport(line.substring(0,i));
        String device="java-"+args[0];
        String paired=server.post("devices/pair",null,"{\"code\":\""+line.substring(i+1)+"\",\"device\":\""+device+"\",\"name\":\"Synthetic\"}");
        Matcher token=Pattern.compile("\"token\":\"([A-Za-z0-9_-]{43})\"").matcher(paired);
        if(!token.find()) throw new AssertionError("pair");
        String status=server.status(token.group(1));
        boolean old=Boolean.parseBoolean(args[0]);
        MediaUpload.Receipt found=MediaUpload.receipt(server,token.group(1),status,"a".repeat(64),10,"Quoted \" sample.wav",args[1],true,()->{});
        if(!found.state().equals(old?"unknown":"missing") || found.offset()!=(old?-1:0)) throw new AssertionError("receipt "+found);
        if(!server.status(token.group(1)).contains("\"last\":\"\"")) throw new AssertionError("query changed sync history");
        // The unchanged v1 uploader works for both old and new receivers.
        MediaUpload file=new MediaUpload(()->new FileInputStream(args[2]),p->{});
        file.send(server,token.group(1),"\"Synthetic.wav\"",args[1],p->{});
        String confirmed=server.status(token.group(1));
        MediaUpload.Receipt received=MediaUpload.receipt(server,token.group(1),confirmed,file.hash,file.size,"Synthetic.wav",args[1],true,()->{});
        if(!received.state().equals(old?"unknown":"received") || received.offset()!=(old?-1:file.size))
            throw new AssertionError("confirmed receipt "+received);
        if(!server.status(token.group(1)).replaceFirst("\"server_time\":[0-9]+", "\"server_time\":0")
                .equals(confirmed.replaceFirst("\"server_time\":[0-9]+","\"server_time\":0")))
            throw new AssertionError("receipt modified upload history");
    }
}
