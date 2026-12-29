package local.lifetrace;

import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.database.sqlite.*;
import android.security.keystore.*;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.*;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;

final class SyncStore extends SQLiteOpenHelper {
    private static final String ALIAS = "LifeTrace.sync.v1";
    private static final Object AUDIO_LOCK = new Object();
    private static final String AUDIO_CONTEXT = "audio_queue.v1";
    // Same-process diagnostic hints only. Never persist or transmit IDs.
    private static final Map<String,String> eventAwaiting = new HashMap<>();
    private static String audioAwaitingId, audioAwaitingDigest;
    private final Context context;
    private final SecretKey key;
    SyncStore(Context context) throws Exception {
        super(context,"sync.db",null,2);
        this.context=context.getApplicationContext();
        synchronized (AUDIO_LOCK) {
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
    }

    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE pair(endpoint TEXT PRIMARY KEY, secret BLOB)");
        db.execSQL("CREATE TABLE pending(id INTEGER PRIMARY KEY, category TEXT, body BLOB)");
        db.execSQL("CREATE TABLE seen(hash TEXT PRIMARY KEY, batch INTEGER, time INTEGER)");
        db.execSQL("CREATE INDEX batch_seen ON seen(batch)");
        createAudioQueue(db);
    }
    private static void createAudioQueue(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE audio_queue(id INTEGER PRIMARY KEY CHECK(id=1), body BLOB NOT NULL)");
    }

    public void onUpgrade(SQLiteDatabase db,int oldVersion,int newVersion) {
        if (oldVersion != 1 || newVersion != 2) throw new IllegalStateException("Unsupported sync store upgrade");
        createAudioQueue(db);
    }

    // An early build with this additive schema must not erase the user's pairing or event queue.
    public void onDowngrade(SQLiteDatabase db,int oldVersion,int newVersion) {
        throw new IllegalStateException("Unsupported sync store downgrade");
    }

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
        synchronized (AUDIO_LOCK) {
            getWritableDatabase().execSQL("INSERT INTO pair VALUES(?,?)",new Object[]{endpoint,seal(endpoint,token)});
            eventAwaiting.clear();
            audioAwaitingId=audioAwaitingDigest=null;
        }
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
        synchronized (AUDIO_LOCK) {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransaction();
            try {
                for (String table : new String[]{"pending","seen","audio_queue","pair"}) db.delete(table,null,null);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            eventAwaiting.clear();
            audioAwaitingId=audioAwaitingDigest=null;
            pruneAudioGrants(null);
        }
    }

    boolean samePair(String endpoint,String token) throws Exception {
        synchronized (AUDIO_LOCK) {
            return endpoint != null && endpoint.equals(endpoint()) && token.equals(token(endpoint));
        }
    }

    void whilePaired(String endpoint,String token,Runnable action) throws Exception {
        synchronized (AUDIO_LOCK) {
            requirePair(endpoint,token);
            action.run();
        }
    }

    boolean clearIfPair(String endpoint,String token) throws Exception {
        synchronized (AUDIO_LOCK) {
            if (!samePair(endpoint,token)) return false;
            clear();
            return true;
        }
    }

    private void requirePair(String endpoint,String token) throws Exception {
        if (!samePair(endpoint,token)) throw new InterruptedException("Pairing changed");
    }

    AudioQueue audioQueue() throws Exception {
        synchronized (AUDIO_LOCK) {
            try (var rows=getReadableDatabase().rawQuery("SELECT body FROM audio_queue WHERE id=1",null)) {
                return rows.moveToFirst() ? AudioQueue.decode(open(AUDIO_CONTEXT,rows.getBlob(0))) : null;
            }
        }
    }

    private void saveAudioQueue(AudioQueue queue) throws Exception {
        if (queue==null || queue.entries.isEmpty()) getWritableDatabase().delete("audio_queue",null,null);
        else getWritableDatabase().execSQL("INSERT OR REPLACE INTO audio_queue VALUES(1,?)",
            new Object[]{seal(AUDIO_CONTEXT,queue.encode())});
    }

    void replaceAudioQueue(String endpoint,String token,String previous,AudioQueue next) throws Exception {
        synchronized (AUDIO_LOCK) {
            requirePair(endpoint,token);
            if (!next.binding.equals(AudioQueue.binding(endpoint,token)))
                throw new InterruptedException("Pairing changed");
            AudioQueue old=audioQueue();
            if (!Objects.equals(previous,old==null ? null : old.id))
                throw new InterruptedException("Queue changed");
            try {
                ContentResolver resolver=context.getContentResolver();
                Set<Uri> persisted=new HashSet<>();
                for (var grant:resolver.getPersistedUriPermissions())
                    if (grant.isReadPermission()) persisted.add(grant.getUri());
                for (AudioQueue.Entry entry:next.entries) if (!entry.watch) {
                    Uri uri=Uri.parse(entry.locator);
                    if (persisted.add(uri))
                        resolver.takePersistableUriPermission(uri,Intent.FLAG_GRANT_READ_URI_PERMISSION);
                }
                saveAudioQueue(next);
                audioAwaitingId=audioAwaitingDigest=null;
            } catch (Exception e) {
                // If obtaining a new grant or writing fails, keep the previous batch and its grants.
                pruneAudioGrants(old);
                throw e;
            }
            pruneAudioGrants(next);
        }
    }

    void acknowledgeAudio(String endpoint,String token,String id,String digest) throws Exception {
        synchronized (AUDIO_LOCK) {
            requirePair(endpoint,token);
            AudioQueue current=audioQueue();
            if (current==null || !id.equals(current.id) ||
                !current.binding.equals(AudioQueue.binding(endpoint,token)))
                throw new InterruptedException("Queue changed");
            AudioQueue next=current.acknowledge(digest);
            saveAudioQueue(next);
            audioAwaitingId=audioAwaitingDigest=null;
            pruneAudioGrants(next);
        }
    }

    void clearAudioQueue() {
        synchronized (AUDIO_LOCK) {
            getWritableDatabase().delete("audio_queue",null,null);
            audioAwaitingId=audioAwaitingDigest=null;
            pruneAudioGrants(null);
        }
    }

    void reconcileAudioGrants() throws Exception {
        synchronized (AUDIO_LOCK) { pruneAudioGrants(audioQueue()); }
    }

    private void pruneAudioGrants(AudioQueue queue) {
        // These apps use persistent read grants only for this queue (no directory grants).
        Set<Uri> keep=new HashSet<>();
        if (queue!=null) for (AudioQueue.Entry entry:queue.entries)
            if (!entry.watch) keep.add(Uri.parse(entry.locator));
        ContentResolver resolver=context.getContentResolver();
        try {
            for (var grant:resolver.getPersistedUriPermissions()) {
                if (grant.isReadPermission() && !keep.contains(grant.getUri())) {
                    try { resolver.releasePersistableUriPermission(grant.getUri(),Intent.FLAG_GRANT_READ_URI_PERMISSION); }
                    catch (RuntimeException ignored) {} // An OS/provider revocation may already have released it.
                }
            }
        } catch (RuntimeException ignored) {
            // On the next foreground launch, reconcile the surviving permissions again.
        }
    }

    Map<String,Integer> pendingByCategory() {
        Map<String,Integer> counts = new HashMap<>();
        try (var rows = getReadableDatabase().rawQuery("SELECT pending.category,count(*) FROM pending "
                + "JOIN seen ON seen.batch=pending.id GROUP BY pending.category",null)) {
            while (rows.moveToNext()) counts.put(rows.getString(0), rows.getInt(1));
        }
        return counts;
    }

    /** Mark the exact pending head only just before starting the network request. */
    void audioAttempt(String endpoint,String token,String id,String digest) throws Exception {
        synchronized (AUDIO_LOCK) {
            requirePair(endpoint,token);
            AudioQueue current=audioQueue();
            if (current==null || current.entries.isEmpty() || !id.equals(current.id) ||
                    !digest.equals(current.entries.get(0).digest))
                throw new InterruptedException("Queue changed");
            audioAwaitingId=id;
            audioAwaitingDigest=digest;
        }
    }

    void audioRejected(String id,String digest) {
        synchronized (AUDIO_LOCK) {
            if (id.equals(audioAwaitingId) && digest.equals(audioAwaitingDigest))
                audioAwaitingId=audioAwaitingDigest=null;
        }
    }

    Integer audioAwaiting(AudioQueue queue) {
        synchronized (AUDIO_LOCK) {
            if (queue==null || queue.entries.isEmpty()) return 0;
            return queue.id.equals(audioAwaitingId) &&
                queue.entries.get(0).digest.equals(audioAwaitingDigest) ? Integer.valueOf(1) : null;
        }
    }

    Integer awaitingByCategory(String category) {
        synchronized (AUDIO_LOCK) {
            String id=eventAwaiting.get(category);
            if (id==null) return null;
            try (var rows=getReadableDatabase().rawQuery(
                    "SELECT count(*) FROM seen JOIN pending ON pending.id=seen.batch "+
                    "WHERE pending.id=? AND pending.category=?",new String[]{id,category})) {
                return rows.moveToFirst() ? rows.getInt(0) : null;
            }
        }
    }

    interface Sender { void send(String json,Transport.Guard attempted) throws Exception; }

    void drain(String category,String endpoint,String token,Sender sender) throws Exception {
        SQLiteDatabase db = getWritableDatabase();
        while (true) {
            String id;
            byte[] body;
            synchronized (AUDIO_LOCK) {
                requirePair(endpoint,token);
                try (var rows = db.rawQuery("SELECT id,body FROM pending WHERE category=? ORDER BY id LIMIT 1",new String[]{category})) {
                    if (!rows.moveToFirst()) return;
                    id = rows.getString(0);
                    body = rows.getBlob(1);
                }
            }
            try {
                sender.send(open(category,body),()->{
                    synchronized (AUDIO_LOCK) {
                        requirePair(endpoint,token);
                        eventAwaiting.put(category,id);
                    }
                });
            } catch (Transport.Failure e) {
                // Definitive rejection is not an outstanding acknowledgement.
                if (e.status>=400 && e.status<500 && e.status!=408)
                    synchronized (AUDIO_LOCK) {eventAwaiting.remove(category,id);}
                throw e;
            }
            synchronized (AUDIO_LOCK) {
                requirePair(endpoint,token);
                db.beginTransaction();
                try {
                    db.execSQL("UPDATE seen SET batch=NULL,time=? WHERE batch=?",new Object[]{System.currentTimeMillis(),id});
                    db.delete("pending","id=?",new String[]{id});
                    db.setTransactionSuccessful();
                } finally { db.endTransaction(); }
                eventAwaiting.remove(category,id);
            }
        }
    }

    final class Batch {
        private final String category, device, endpoint, token;
        private final Map<String,String> buffer = new LinkedHashMap<>();
        private int size;
        Batch(String category,String device,String endpoint,String token) throws Exception {
            this.category = category;
            this.device = device;
            this.endpoint = endpoint;
            this.token = token;
            synchronized (AUDIO_LOCK) {
                requirePair(endpoint,token);
                getWritableDatabase().delete("seen","batch IS NULL AND time<?",
                    new String[]{Long.toString(System.currentTimeMillis()-8L*86400000)});
            }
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
            synchronized (AUDIO_LOCK) {
                requirePair(endpoint,token);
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
            }
            size = 0;
            buffer.clear();
        }
    }
}
