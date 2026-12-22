package local.lifetrace;

enum SyncPolicy {
    SKIP, RETRY, COLLECT;

    static SyncPolicy mode(String category,boolean selected,boolean granted,boolean background) {
        if (!selected || !granted) return SKIP;
        // No READ_HEALTH_DATA_IN_BACKGROUND permission. Only retry foreground batches.
        if (background && !"USAGE".equals(category)) return RETRY;
        return COLLECT;
    }
}
