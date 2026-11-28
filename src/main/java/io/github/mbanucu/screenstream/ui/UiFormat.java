package io.github.mbanucu.screenstream.ui;

/**
 * The three renderings of one {@link UiSnapshot}.
 *
 * <p>The tree is read once; choosing a format only chooses an encoder. No
 * encoder can see a screen the others do not.
 */
public enum UiFormat {
    /** The {@code uiautomator} {@code hierarchy}/{@code node} document. */
    XML,
    /** The versioned tree with stable field names and integer bounds. */
    JSON,
    /** One visible text or content description per line, in document order. */
    TEXT;

    /**
     * The format named by a wire value, or {@code null} when it is not one.
     *
     * <p>Accepting either case keeps a shell caller from having to know that the
     * enum is upper case.
     */
    public static UiFormat of(String name) {
        if (name == null) {
            return null;
        }
        for (UiFormat format : values()) {
            if (format.name().equalsIgnoreCase(name.trim())) {
                return format;
            }
        }
        return null;
    }
}
