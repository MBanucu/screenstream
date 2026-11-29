package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * The last {@value #CAPACITY} accessibility events, newest last.
 *
 * <p>A ring, not a queue: the callback appends and returns, and a consumer that
 * falls behind loses the oldest event rather than growing the process. Each
 * append takes the next {@link UiEvent#n}, so a caller can ask for "the last 32"
 * or "everything newer than the last revision I saw" without a cursor.
 *
 * <p>The class is plain Java and synchronized; the accessibility callback and a
 * control-provider binder thread are different threads.
 */
public final class UiEventRing {

    /** The documented bound: 512 records, about 160 KB at the typical line size. */
    public static final int CAPACITY = 512;

    private final UiEvent[] items;
    private int start;
    private int count;
    private long nextN = 1;

    public UiEventRing() {
        this(CAPACITY);
    }

    public UiEventRing(int capacity) {
        if (capacity <= 0) {
            throw new IllegalArgumentException("capacity must be positive");
        }
        this.items = new UiEvent[capacity];
    }

    /**
     * Appends one event and returns its record.
     *
     * <p>The caller may assign the read's revision with {@link
     * UiEvent#snapshot(long)} when that read completes. The record is already in
     * the ring, so a concurrent reader sees it with {@code snapshot} 0 until
     * then, which is the documented "coalesced" value.
     */
    public synchronized UiEvent append(long deviceNs, long eventTimeMs, int type,
            String typeName, String pkg, String cls, List<String> contentChangeTypes,
            int windowId) {
        UiEvent event = new UiEvent(nextN++, deviceNs, eventTimeMs, type, typeName,
                pkg, cls, contentChangeTypes, windowId, 0);
        if (count == items.length) {
            items[start] = event;
            start = (start + 1) % items.length;
        } else {
            items[(start + count) % items.length] = event;
            count++;
        }
        return event;
    }

    /** How many records the ring currently holds; never more than its capacity. */
    public synchronized int size() {
        return count;
    }

    /** The newest record, or null when nothing has arrived. */
    public synchronized UiEvent newest() {
        return count == 0 ? null : items[(start + count - 1) % items.length];
    }

    /**
     * The newest {@code limit} records, oldest first.
     *
     * <p>With {@code since} the result starts after the newest event whose
     * snapshot revision is at or before it; an event with revision 0 is coalesced
     * and does not end the window. A non-positive {@code since} means no filter.
     */
    public synchronized List<UiEvent> recent(int limit, boolean since, long revision) {
        if (limit <= 0 || count == 0) {
            return Collections.emptyList();
        }
        int from = 0;
        if (since && revision > 0) {
            for (int i = count - 1; i >= 0; i--) {
                long snapshot = at(i).snapshot();
                if (snapshot != 0 && snapshot <= revision) {
                    from = i + 1;
                    break;
                }
            }
        }
        int begin = Math.max(from, count - limit);
        if (begin >= count) {
            return Collections.emptyList();
        }
        List<UiEvent> out = new ArrayList<>(count - begin);
        for (int i = begin; i < count; i++) {
            out.add(at(i));
        }
        return Collections.unmodifiableList(out);
    }

    /** Drops every record; used when a caller asks for the ring to start over. */
    public synchronized void clear() {
        for (int i = 0; i < items.length; i++) {
            items[i] = null;
        }
        start = 0;
        count = 0;
    }

    private UiEvent at(int index) {
        return items[(start + index) % items.length];
    }
}
