package local.lifetrace;
import java.util.*;
public class SessionCheck {
    public static void main(String[] args) throws Exception {
        List<String> out = new ArrayList<>();
        Sessions s = new Sessions((app,a,b) -> out.add(app+a+"-"+b));
        s.pause("p","A",1000);
        s.resume("p","A",2000);
        s.resume("p","B",3000);
        s.pause("p","A",4000);
        s.pause("p","B",5000);
        s.resume("p","A",6000);
        s.clear();
        s.pause("p","A",7000);
        if (!out.equals(List.of("p2000-5000"))) throw new AssertionError(out);
    }
}
