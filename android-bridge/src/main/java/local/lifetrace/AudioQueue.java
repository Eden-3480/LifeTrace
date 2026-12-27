package local.lifetrace;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.*;

/** Bounded metadata only. SyncStore seals this snapshot; original recordings stay in place. */
final class AudioQueue {
    static final int LIMIT = MediaUpload.LIMIT;
    private static final int MAX_ENCODED = 360_000;
    final String id, binding;
    final List<Entry> entries;

    static final class Entry {
        final boolean watch;
        final String locator, title, digest, stamp;
        final int size;

        Entry(boolean watch,String locator,String title,String digest,int size,String stamp) {
            if (locator == null || locator.length() > 4096 ||
                (watch ? !locator.matches("Watch_[0-9]{8}_[0-9]{6}(_[0-9]+)?\\.(?i:m4a|wav)") :
                         !locator.startsWith("content://")) ||
                title == null || title.length() > 180 || !title.matches(".+\\.(?i:m4a|wav)") ||
                title.chars().anyMatch(c -> c < 32 || c == 127 || c == '/' || c == '\\' || c == ':') ||
                digest == null || !digest.matches("[a-f0-9]{64}") || size < 1 || size > MediaUpload.MAX ||
                stamp == null || stamp.length() > 40)
                throw new IllegalArgumentException("Invalid recording metadata");
            this.watch=watch;
            this.locator=locator;
            this.title=title;
            this.digest=digest;
            this.size=size;
            this.stamp=OffsetDateTime.parse(stamp).withNano(0).toString();
        }

        Entry at(String start) {
            return new Entry(watch,locator,title,digest,size,start);
        }

        boolean matches(MediaUpload current) {
            return current.size == size && digest.equals(current.hash);
        }
    }

    static String binding(String endpoint,String token) {
        return Transport.digest((endpoint+"\n"+token).getBytes(StandardCharsets.UTF_8));
    }

    static List<Entry> unique(Collection<Entry> entries) {
        Map<String,Entry> seen=new LinkedHashMap<>();
        for (Entry entry : entries) seen.putIfAbsent(entry.digest,entry);
        return new ArrayList<>(seen.values());
    }

    static AudioQueue create(String endpoint,String token,List<Entry> entries) {
        return new AudioQueue(UUID.randomUUID().toString(),binding(endpoint,token),unique(entries));
    }

    private AudioQueue(String id,String binding,List<Entry> entries) {
        if (!UUID.fromString(id).toString().equals(id) || !binding.matches("[a-f0-9]{64}") ||
            entries.size() > LIMIT || unique(entries).size()!=entries.size())
            throw new IllegalArgumentException("Invalid recording queue");
        this.id=id;
        this.binding=binding;
        this.entries=Collections.unmodifiableList(new ArrayList<>(entries));
    }

    AudioQueue acknowledge(String digest) {
        if (entries.isEmpty() || !entries.get(0).digest.equals(digest))
            throw new IllegalStateException("Only the confirmed head can be removed");
        return new AudioQueue(id,binding,entries.subList(1,entries.size()));
    }

    String encode() throws IOException {
        ByteArrayOutputStream bytes=new ByteArrayOutputStream();
        try (DataOutputStream out=new DataOutputStream(bytes)) {
            out.writeByte(1);
            out.writeUTF(id);
            out.writeUTF(binding);
            out.writeByte(entries.size());
            for (Entry entry:entries) {
                out.writeBoolean(entry.watch);
                out.writeUTF(entry.locator);
                out.writeUTF(entry.title);
                out.writeUTF(entry.digest);
                out.writeInt(entry.size);
                out.writeUTF(entry.stamp);
            }
        }
        return Base64.getEncoder().encodeToString(bytes.toByteArray());
    }

    static AudioQueue decode(String text) throws IOException {
        if (text.length() > MAX_ENCODED) throw new IOException("Recording queue too large");
        try (DataInputStream in=new DataInputStream(new ByteArrayInputStream(Base64.getDecoder().decode(text)))) {
            if (in.readUnsignedByte()!=1) throw new IOException("Unknown recording queue format");
            String id=in.readUTF(), binding=in.readUTF();
            int count=in.readUnsignedByte();
            if (count > LIMIT) throw new IOException("Too many recordings");
            List<Entry> entries=new ArrayList<>();
            for (int index=0;index<count;index++)
                entries.add(new Entry(in.readBoolean(),in.readUTF(),in.readUTF(),in.readUTF(),in.readInt(),in.readUTF()));
            if (in.read()!=-1) throw new IOException("Trailing recording queue data");
            return new AudioQueue(id,binding,entries);
        } catch (IllegalArgumentException | java.time.DateTimeException e) {
            throw new IOException("Invalid recording queue",e);
        }
    }
}
