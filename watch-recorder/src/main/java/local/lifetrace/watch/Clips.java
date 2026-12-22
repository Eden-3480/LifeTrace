package local.lifetrace.watch;

import java.io.File;
import java.text.SimpleDateFormat;
import java.util.*;

final class Clips {
    static File[] list(File root) {
        File[] files=root.listFiles(f->f.isFile() && f.getName().endsWith(".m4a"));
        if(files==null) return new File[0];
        Arrays.sort(files, Comparator.comparingLong(File::lastModified).reversed());
        return files;
    }

    static File next(File root,long time) {
        String prefix=new SimpleDateFormat("'Watch_'yyyyMMdd_HHmmss",Locale.ROOT).format(new Date(time));
        for(int i=0;;i++) {
            String name=prefix+(i==0?"":"_"+i);
            File partial=new File(root,name+".part");
            if(!partial.exists() && !new File(root,name+".m4a").exists()) return partial;
        }
    }
}
