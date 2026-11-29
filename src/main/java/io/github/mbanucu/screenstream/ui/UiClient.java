package io.github.mbanucu.screenstream.ui;

import java.io.BufferedInputStream;
import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;

/**
 * A small consumer of the live UI stream, for a library caller and for the
 * hermetic tests.
 *
 * <p>It reads one message at a time: the {@link UiWire.Header} and its UTF-8
 * payload. A wrong magic or a different major version is a {@link
 * UiWire.BadFrame} with a sentence, before the payload is read. The Python client
 * is issue #37; this is the JVM side of the same wire.
 */
public final class UiClient implements Closeable {

    private final Socket socket;
    private final InputStream input;

    private UiClient(Socket socket) throws IOException {
        this.socket = socket;
        this.input = new BufferedInputStream(socket.getInputStream());
    }

    /** Connect to {@code 127.0.0.1:port}, waiting at most {@code timeoutMs} to connect. */
    public static UiClient connect(int port, int timeoutMs) throws IOException {
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port),
                    Math.max(1, timeoutMs));
            return new UiClient(socket);
        } catch (IOException failed) {
            try {
                socket.close();
            } catch (IOException ignored) {
                // the connect already failed
            }
            throw failed;
        }
    }

    /** Read one complete message, timing out after {@code timeoutMs}. */
    public UiWire.Message read(int timeoutMs) throws IOException {
        socket.setSoTimeout(Math.max(1, timeoutMs));
        try {
            return UiWire.read(input);
        } catch (UiWire.BadFrame refused) {
            throw new IOException(refused.getMessage(), refused);
        }
    }

    @Override
    public void close() {
        try {
            socket.close();
        } catch (IOException ignored) {
            // closing what is already gone
        }
    }
}
