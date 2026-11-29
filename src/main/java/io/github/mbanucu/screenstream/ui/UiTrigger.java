package io.github.mbanucu.screenstream.ui;

/**
 * What caused one read of the accessibility tree.
 *
 * <p>This is the {@code trigger} column of {@code index.csv}: {@code start} for
 * the first read after the service is bound or recording begins, {@code change}
 * for a debounced accessibility event, {@code request} for an explicit {@code
 * ui} call, and {@code clock} for a marker a caller asks for. The name is part of
 * the recorded file format, so it is lower case and never localised.
 */
public enum UiTrigger {
    /** The first read after the service was bound or recording was started. */
    START("start"),
    /** A debounced accessibility change. */
    CHANGE("change"),
    /** An explicit one-shot read from the {@code ui} control method. */
    REQUEST("request"),
    /** A marker a caller asked for, so a run can be aligned with a clock. */
    CLOCK("clock");

    private final String wire;

    UiTrigger(String wire) {
        this.wire = wire;
    }

    /** The spelling in {@code index.csv}. */
    public String wire() {
        return wire;
    }
}
