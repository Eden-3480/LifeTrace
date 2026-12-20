package local.lifetrace;

import android.content.Context;
import android.database.sqlite.*;
import android.security.keystore.*;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.*;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;

final class SyncStore extends SQLiteOpenHelper {
    private static final String ALIAS = "LifeTrace.sync.v1";
    private final SecretKey key;
    SyncStore(Context context) throws Exception {
        super(context,"sync.db",null,1);
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        if (!ks.containsAlias(ALIAS)) {
            KeyGenerator generator = KeyGenerator.getInstance("AES","AndroidKeyStore");
            generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
            generator.generateKey();
        }
        key = (SecretKey)ks.getKey(ALIAS,null);
    }

    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE pair(endpoint TEXT PRIMARY KEY, secret BLOB)");
        db.execSQL("CREATE TABLE pending(id INTEGER PRIMARY KEY, category TEXT, body BLOB)");
        db.execSQL("CREATE TABLE seen(hash TEXT PRIMARY KEY, batch INTEGER, time INTEGER)");
        db.execSQL("CREATE INDEX batch_seen ON seen(batch)");
    }
    public void onUpgrade(SQLiteDatabase db,int oldVersion,int newVersion) { throw new IllegalStateException(); }

    private byte[] seal(String context,String text) throws Exception {
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.ENCRYPT_MODE,key);
        c.updateAAD(context.getBytes(StandardCharsets.UTF_8));
        byte[] data = c.doFinal(text.getBytes(StandardCharsets.UTF_8));
        byte[] iv = c.getIV();
        if (iv.length!=12) throw new IllegalStateException();
        byte[] result = Arrays.copyOf(iv,12+data.length);
        System.arraycopy(data,0,result,12,data.length);
        return result;
    }

    private String open(String context,byte[] bytes) throws Exception {
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE,key,new GCMParameterSpec(128,bytes,0,12));
        c.updateAAD(context.getBytes(StandardCharsets.UTF_8));
        return new String(c.doFinal(bytes,12,bytes.length-12),StandardCharsets.UTF_8);
    }

    void pair(String endpoint,String token) throws Exception {
        getWritableDatabase().execSQL("INSERT INTO pair VALUES(?,?)",new Object[]{endpoint,seal(endpoint,token)});
    }

    String endpoint() {
        try (var rows = getReadableDatabase().rawQuery("SELECT endpoint FROM pair",null)) {
            return rows.moveToFirst() ? rows.getString(0) : null;
        }
    }

    String token(String endpoint) throws Exception {
        try (var rows = getReadableDatabase().rawQuery("SELECT secret FROM pair WHERE endpoint=?",new String[]{endpoint})) {
            if (!rows.moveToFirst()) throw new IllegalStateException();
            return open(endpoint,rows.getBlob(0));
        }
    }

    void clear() {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            for (String table : new String[]{"pending","seen","pair"}) db.delete(table,null,null);
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    int pending() {
        try (var rows = getReadableDatabase().rawQuery("SELECT count(*) FROM seen WHERE batch IS NOT NULL",null)) {
            rows.moveToFirst();
            return rows.getInt(0);
        }
    }

    interface Sender { void send(String json) throws Exception; }

    void drain(String category,Sender sender) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        while (true) {
            String id;
            byte[] body;
            try (var rows = db.rawQuery("SELECT id,body FROM pending WHERE category=? ORDER BY id LIMIT 1",new String[]{category})) {
                if (!rows.moveToFirst()) return;
                id = rows.getString(0);
                body = rows.getBlob(1);
            }
            sender.send(open(category,body));
            db.beginTransaction();
            try {
                db.execSQL("UPDATE seen SET batch=NULL,time=? WHERE batch=?",new Object[]{System.currentTimeMillis(),id});
                db.delete("pending","id=?",new String[]{id});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        }
    }

    final class Batch {
        private final String category, device;
        private final Map<String,String> buffer = new LinkedHashMap<>();
        private int size;
        Batch(String category,String device) {
            this.category = category;
            this.device = device;
            getWritableDatabase().delete("seen","batch IS NULL AND time<?",
                new String[]{Long.toString(System.currentTimeMillis()-8L*86400000)});
        }

        void add(String event) throws Exception {
            byte[] bytes = event.getBytes(StandardCharsets.UTF_8);
            String hash = Transport.digest(bytes);
            if (buffer.containsKey(hash)) return;
            try (var rows = getReadableDatabase().rawQuery("SELECT 1 FROM seen WHERE hash=?",new String[]{hash})) {
                if (rows.moveToFirst()) return;
            }
            if (bytes.length>1000000) throw new IllegalArgumentException();
            if (size+bytes.length>1000000 || buffer.size()==200) flush();
            size+=bytes.length;
            buffer.put(hash,event);
        }

        void flush() throws Exception {
            if (buffer.isEmpty()) return;
            String json = "{\"device\":\""+device+"\",\"events\":["+String.join(",",buffer.values())+"]}";
            byte[] sealed = seal(category,json);
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransaction();
            try (var insert = db.compileStatement("INSERT INTO pending(category,body) VALUES(?,?)");
                 var seen = db.compileStatement("INSERT INTO seen VALUES(?,?,0)")) {
                insert.bindString(1,category);
                insert.bindBlob(2,sealed);
                seen.bindLong(2,insert.executeInsert());
                for (String hash : buffer.keySet()) {
                    seen.bindString(1,hash);
                    seen.executeInsert();
                }
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            size = 0;
            buffer.clear();
        }
    }
}
