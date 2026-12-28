import java.io.*;
import java.security.*;
import java.security.cert.X509Certificate;
import java.util.List;
import com.android.apksig.*;

public class PackageCheck {
    public static void main(String[] args) throws Exception {
        char[] pw=System.getenv("LT_DEBUG_STOREPASS").toCharArray();
        KeyStore ks=KeyStore.getInstance(new File(args[0]),pw);
        var cert=(X509Certificate)ks.getCertificate("lifetrace");
        if (args.length == 4) {
            var previous = new ApkVerifier.Builder(new File(args[3])).build().verify();
            if (!previous.isVerified() || !previous.getSignerCertificates().equals(List.of(cert)))
                throw new Exception("Previous APK has an invalid or different signer");
            System.out.println("Previous APK signer matches");
        }
        var signer=new ApkSigner.SignerConfig.Builder("DEBUG",
            (PrivateKey)ks.getKey("lifetrace",pw),List.of(cert)).build();
        File file=new File(args[2]);
        new ApkSigner.Builder(List.of(signer)).setInputApk(new File(args[1]))
            .setOutputApk(file).setV1SigningEnabled(true).setV2SigningEnabled(true)
            .setV3SigningEnabled(true).setV4SigningEnabled(false).build().sign();
        var check=new ApkVerifier.Builder(file).build().verify();
        if (!check.isVerified() || !cert.equals(check.getSignerCertificates().get(0)))
            throw new Exception(check.getErrors().toString());
        System.out.println(file+" signature verified");
    }
}
