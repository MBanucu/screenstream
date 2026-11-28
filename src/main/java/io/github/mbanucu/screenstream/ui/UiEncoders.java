package io.github.mbanucu.screenstream.ui;

/**
 * The one switch from a format name to an encoder and a file extension.
 *
 * <p>{@link UI#encode} and the {@code ui} control method both use this, so the
 * bytes a caller writes are the bytes a subscriber would receive: there is no
 * second place that can choose a different encoder or extension.
 */
final class UiEncoders {

    private UiEncoders() {
    }

    static String encode(UiSnapshot snapshot, UiFormat format) {
        switch (format) {
            case XML:
                return XmlEncoder.encode(snapshot);
            case JSON:
                return JsonEncoder.encode(snapshot);
            case TEXT:
                return TextEncoder.encode(snapshot);
            default:
                throw new IllegalArgumentException("unknown format " + format);
        }
    }

    /** The lower-case name a reply carries: {@code xml}, {@code json}, {@code text}. */
    static String wire(UiFormat format) {
        return format.name().toLowerCase(java.util.Locale.US);
    }

    /** The default file extension: {@code xml}, {@code json}, {@code txt}. */
    static String extension(UiFormat format) {
        return format == UiFormat.TEXT ? "txt" : wire(format);
    }
}
