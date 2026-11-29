package io.github.mbanucu.screenstream.ui;

import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/**
 * The versioned frame the UI stream puts on the wire.
 *
 * <p>It is the pixel stream's shape: a fixed big-endian header, then the payload,
 * then nothing until the next header. Every field has one meaning in every
 * message, and a new field is a version 2 header rather than a reinterpretation
 * of this one.
 *
 * <pre>
 * offset size field
 * 0      4    magic "SSUI"
 * 4      2    version (1)
 * 6      2    flags (bit 0: snapshot, bit 1: event)
 * 8      8    device_ns       (elapsed realtime at read; event receipt for an event)
 * 16     8    event_time_ms   (uptime; 0 when not from an event)
 * 24     8    revision        (monotonic; 0 for an event that caused no snapshot)
 * 32     4    format          (0 xml, 1 json, 2 text, 3 event-json)
 * 36     4    type            (AccessibilityEvent type int; 0 for a snapshot)
 * 40     4    payload length
 * 44     ...  payload bytes (UTF-8)
 * </pre>
 *
 * <p>The encoder and the parser live together so a test can build one header
 * without a device and read it back exactly, and so a client cannot quietly
 * disagree with the server about an offset.
 */
public final class UiWire {

    /** The four bytes every UI frame starts with. */
    public static final byte[] MAGIC = {'S', 'S', 'U', 'I'};
    /** The header version this build writes; a different major is refused. */
    public static final int VERSION = 1;
    /** Fixed header bytes before the payload. */
    public static final int HEADER_BYTES = 44;
    /** A snapshot message: payload is one of the three snapshot encodings. */
    public static final int FLAG_SNAPSHOT = 1;
    /** An event message: payload is the event JSON line. */
    public static final int FLAG_EVENT = 1 << 1;
    /** The known flag bits; a reader ignores any other bit it does not understand. */
    public static final int KNOWN_FLAGS = FLAG_SNAPSHOT | FLAG_EVENT;
    /** Format codes in the header, in the same order as {@link UiFormat}. */
    public static final int FORMAT_XML = 0;
    public static final int FORMAT_JSON = 1;
    public static final int FORMAT_TEXT = 2;
    public static final int FORMAT_EVENT_JSON = 3;

    private UiWire() {
    }

    /** The header's format code for one of the three snapshot encodings. */
    public static int formatCode(UiFormat format) {
        switch (format) {
            case XML:
                return FORMAT_XML;
            case JSON:
                return FORMAT_JSON;
            case TEXT:
                return FORMAT_TEXT;
            default:
                throw new IllegalArgumentException("unknown format " + format);
        }
    }

    /** One frame: a header and its UTF-8 payload, with no trailing bytes. */
    public static byte[] frame(int flags, long deviceNs, long eventTimeMs, long revision,
            int format, int type, byte[] payload) {
        byte[] bytes = payload == null ? new byte[0] : payload;
        ByteBuffer header = ByteBuffer.allocate(HEADER_BYTES + bytes.length);
        header.order(ByteOrder.BIG_ENDIAN);
        header.put(MAGIC);
        header.putShort((short) VERSION);
        header.putShort((short) flags);
        header.putLong(deviceNs);
        header.putLong(eventTimeMs);
        header.putLong(revision);
        header.putInt(format);
        header.putInt(type);
        header.putInt(bytes.length);
        header.put(bytes);
        return header.array();
    }

    /** A snapshot frame for one {@link UiFormat}, exactly what {@code ui} writes. */
    public static byte[] snapshot(UiSnapshot snapshot, UiFormat format) {
        if (snapshot == null) {
            throw new IllegalArgumentException("no snapshot to send");
        }
        if (format == null) {
            throw new IllegalArgumentException("no format to send");
        }
        byte[] payload = UiEncoders.encode(snapshot, format)
                .getBytes(StandardCharsets.UTF_8);
        return frame(FLAG_SNAPSHOT, snapshot.device_ns, snapshot.event_time_ms,
                snapshot.revision, formatCode(format), 0, payload);
    }

    /** An event frame: the same JSON line {@code ui_events} serves. */
    public static byte[] event(UiEvent event) {
        if (event == null) {
            throw new IllegalArgumentException("no event to send");
        }
        byte[] payload = event.json().getBytes(StandardCharsets.UTF_8);
        return frame(FLAG_EVENT, event.device_ns, event.event_time_ms,
                event.snapshot(), FORMAT_EVENT_JSON, event.type, payload);
    }

    /** Parse one complete frame, header and payload, from a byte array. */
    public static Message parse(byte[] frame) throws BadFrame {
        Header header = header(frame, 0);
        if (frame.length != HEADER_BYTES + header.payloadLength) {
            throw new BadFrame("a " + header.payloadLength + "-byte payload needs "
                    + (HEADER_BYTES + header.payloadLength) + " bytes, not "
                    + frame.length);
        }
        byte[] payload = Arrays.copyOfRange(frame, HEADER_BYTES, frame.length);
        return new Message(header, payload);
    }

    /** Parse just the fixed header, which is all a client needs to size the payload. */
    public static Header header(byte[] bytes, int offset) throws BadFrame {
        if (bytes == null || bytes.length - offset < HEADER_BYTES) {
            throw new BadFrame("a frame needs a " + HEADER_BYTES + "-byte header");
        }
        ByteBuffer header = ByteBuffer.wrap(bytes, offset, HEADER_BYTES)
                .order(ByteOrder.BIG_ENDIAN);
        byte[] magic = new byte[4];
        header.get(magic);
        if (!Arrays.equals(MAGIC, magic)) {
            throw new BadFrame("not a UI frame: magic is "
                    + printable(magic) + ", not SSUI");
        }
        int version = header.getShort() & 0xFFFF;
        if (version != VERSION) {
            throw new BadFrame("UI protocol version " + version
                    + " is not supported; this build reads version " + VERSION);
        }
        int flags = header.getShort() & 0xFFFF;
        long deviceNs = header.getLong();
        long eventTimeMs = header.getLong();
        long revision = header.getLong();
        int format = header.getInt();
        int type = header.getInt();
        int payloadLength = header.getInt();
        if (payloadLength < 0) {
            throw new BadFrame("a frame cannot have a negative payload length");
        }
        return new Header(version, flags, deviceNs, eventTimeMs, revision,
                format, type, payloadLength);
    }

    /** Read one complete frame from a stream, refusing what this version cannot read. */
    public static Message read(InputStream input) throws IOException, BadFrame {
        byte[] header = new byte[HEADER_BYTES];
        readFully(input, header);
        Header parsed = header(header, 0);
        byte[] payload = new byte[parsed.payloadLength];
        readFully(input, payload);
        return new Message(parsed, payload);
    }

    private static void readFully(InputStream input, byte[] bytes) throws IOException {
        int offset = 0;
        while (offset < bytes.length) {
            int read = input.read(bytes, offset, bytes.length - offset);
            if (read < 0) {
                throw new EOFException("the stream closed in the middle of a UI frame");
            }
            offset += read;
        }
    }

    private static String printable(byte[] bytes) {
        StringBuilder text = new StringBuilder();
        for (byte value : bytes) {
            int c = value & 0xFF;
            text.append(c >= 0x20 && c < 0x7F ? (char) c : '.');
        }
        return text.toString();
    }

    /** The fixed part of one frame. */
    public static final class Header {
        public final int version;
        public final int flags;
        public final long device_ns;
        public final long event_time_ms;
        public final long revision;
        public final int format;
        public final int type;
        public final int payloadLength;

        Header(int version, int flags, long device_ns, long event_time_ms,
                long revision, int format, int type, int payloadLength) {
            this.version = version;
            this.flags = flags;
            this.device_ns = device_ns;
            this.event_time_ms = event_time_ms;
            this.revision = revision;
            this.format = format;
            this.type = type;
            this.payloadLength = payloadLength;
        }

        public boolean snapshot() {
            return (flags & FLAG_SNAPSHOT) != 0;
        }

        public boolean event() {
            return (flags & FLAG_EVENT) != 0;
        }

        /** Flags this version does not know, which a reader may ignore. */
        public int unknownFlags() {
            return flags & ~KNOWN_FLAGS;
        }
    }

    /** One parsed frame: its header and the UTF-8 payload bytes. */
    public static final class Message {
        public final Header header;
        public final byte[] payload;

        Message(Header header, byte[] payload) {
            this.header = header;
            this.payload = payload;
        }

        public String text() {
            return new String(payload, StandardCharsets.UTF_8);
        }
    }

    /** A byte string that is not a frame this version can read. */
    public static final class BadFrame extends Exception {
        public BadFrame(String message) {
            super(message);
        }
    }
}
