package local.lifetrace;

enum SyncPolicy {
    SKIP, RETRY, COLLECT;

    static SyncPolicy mode(String category,boolean selected,boolean granted,boolean background) {
        if (!selected || !granted) return SKIP;
        // No READ_HEALTH_DATA_IN_BACKGROUND permission. Only retry foreground batches.
        if (background && !"USAGE".equals(category)) return RETRY;
        return COLLECT;
    }
    // An asynchronous provider failure can precede the OS permission update.
    static boolean canFlush(boolean completed, boolean selected, boolean granted) {
        return completed && selected && granted;
    }

    static void requireRead(boolean selected,boolean granted) {
        if (!selected || !granted) throw new SecurityException("Source authorization changed");
    }

    static final class SendPermissionChanged extends Exception {}

    static void requireSend(boolean selected,boolean granted) throws SendPermissionChanged {
        if (!selected || !granted) throw new SendPermissionChanged();
    }

    // A misbehaving Health Connect provider must not trap a sync in a repeated page.
    static final class PageCursor {
        private final java.util.Set<Long> seen=new java.util.HashSet<>();
        boolean advance(long next) {
            if (next==-1) return false;
            if (seen.size()>=2000 || !seen.add(next))
                throw new IllegalArgumentException("Invalid or repeated page token");
            return true;
        }
    }
}
