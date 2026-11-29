package io.github.mbanucu.screenstream.ui;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.StandardSocketOptions;
import java.nio.ByteBuffer;
import java.nio.channels.ServerSocketChannel;
import java.nio.channels.SocketChannel;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Supplier;
import java.util.logging.Level;
import java.util.logging.Logger;

/**
 * The live UI stream: snapshots and accessibility events on a loopback port.
 *
 * <p>This is the pixel stream's sibling. The tree is read once per revision and
 * encoded once; the bytes are handed to every subscriber, so a consumer never
 * causes a second accessibility traversal. A slow consumer loses the middle of a
 * sequence, never the newest snapshot, and never stalls the producer: each client
 * has a one-deep snapshot mailbox (the newest replaces the pending one) and a
 * small bounded event queue (oldest is dropped and counted).
 *
 * <p>The accessibility worker only calls {@link #publish(UiSnapshot)}. That call
 * encodes and enqueues; every socket write happens on a client's own thread.
 *
 * <p>The class has no Android dependency. {@link UiService} supplies the snapshots
 * and the event ring through {@link #start}; a hermetic test can supply the same
 * two things with plain Java objects.
 */
public final class UiServer implements AutoCloseable {

    /** The port the UI stream uses by convention, next to 7100 and 7101. */
    public static final int PORT = 7102;
    /** How many events one client may fall behind before the oldest is dropped. */
    public static final int EVENT_QUEUE = 64;
    /** How long a client may make no write progress before it is disconnected. */
    static final long WRITE_DEADLINE_MS = 2000;

    private static final Logger LOG = Logger.getLogger("io.github.mbanucu.screenstream.ui");
    private static final Object ACTIVE = new Object();
    private static volatile UiServer active;

    private final ServerSocketChannel server;
    private final int port;
    private final Supplier<UiSnapshot> feed;
    private final UiEventRing ring;
    private final boolean sendEvents;
    private final List<UiFormat> formats;
    private final int history;
    private final List<Client> clients = new ArrayList<>();
    private final Object stateLock = new Object();
    private final AtomicLong dropped = new AtomicLong();
    private volatile boolean closed;
    private long lastEventN;

    /**
     * Starts the one UI stream, or returns the one already running.
     *
     * <p>The port may be 0, which asks the kernel for a free one; the actual port
     * is {@link #port()}. A start while a stream is running changes nothing, so
     * two {@code ui_start} calls return the same port; {@code ui_stop} is the way
     * to replace it.
     */
    public static UiServer start(int requestedPort, boolean events, List<UiFormat> formats,
            int history, Supplier<UiSnapshot> feed, UiEventRing ring) throws IOException {
        synchronized (ACTIVE) {
            if (active != null) {
                return active;
            }
            UiServer server = new UiServer(requestedPort, events, formats, history,
                    feed, ring);
            active = server;
            return server;
        }
    }

    /** The running stream, or null. */
    public static UiServer active() {
        return active;
    }

    /** The bound port, or -1 when nothing is listening. */
    public static int activePort() {
        UiServer server = active;
        return server == null ? -1 : server.port();
    }

    /** Subscribers currently attached, or 0. */
    public static int activeClients() {
        UiServer server = active;
        return server == null ? 0 : server.clients();
    }

    /** Messages dropped for a slow subscriber since the stream started, or 0. */
    public static long activeDropped() {
        UiServer server = active;
        return server == null ? 0 : server.dropped();
    }

    /** Hands a revision to the running stream, if any; the accessibility worker's only call. */
    public static void publishActive(UiSnapshot snapshot) {
        UiServer server = active;
        if (server != null) {
            server.publish(snapshot);
        }
    }

    /** Stops listening and disconnects every subscriber; safe to call twice. */
    public static void stop() {
        UiServer server;
        synchronized (ACTIVE) {
            server = active;
            active = null;
        }
        if (server != null) {
            server.shutdown();
        }
    }

    private UiServer(int requestedPort, boolean events, List<UiFormat> formats, int history,
            Supplier<UiSnapshot> feed, UiEventRing ring) throws IOException {
        if (feed == null) {
            throw new IllegalArgumentException("no snapshot source");
        }
        if (formats == null || formats.isEmpty()) {
            throw new IllegalArgumentException("no snapshot format");
        }
        this.feed = feed;
        this.ring = ring;
        this.sendEvents = events;
        this.formats = Collections.unmodifiableList(new ArrayList<>(formats));
        this.history = Math.max(0, history);
        server = ServerSocketChannel.open();
        try {
            server.setOption(StandardSocketOptions.SO_REUSEADDR, true);
            server.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"),
                    requestedPort));
        } catch (IOException failed) {
            try {
                server.close();
            } catch (IOException ignored) {
                // the bind already failed
            }
            throw failed;
        }
        port = ((InetSocketAddress) server.getLocalAddress()).getPort();
        synchronized (stateLock) {
            lastEventN = newestEventN();
        }
        Thread acceptor = new Thread(this::accept, "screen-stream-ui-accept");
        acceptor.setDaemon(true);
        acceptor.start();
        LOG.info("ui stream on 127.0.0.1:" + port);
    }

    /** The port it bound, which is the requested one unless that was 0. */
    public int port() {
        return port;
    }

    /** Subscribers attached now. */
    public int clients() {
        synchronized (stateLock) {
            return clients.size();
        }
    }

    /** Messages dropped because a subscriber could not keep up. */
    public long dropped() {
        return dropped.get();
    }

    /** The formats a snapshot revision is sent in, in the requested order. */
    public List<UiFormat> formats() {
        return formats;
    }

    public boolean events() {
        return sendEvents;
    }

    public int history() {
        return history;
    }

    /**
     * Encodes and fans out one revision, then any events not yet handed to
     * subscribers. Called on the accessibility worker; it writes no socket.
     */
    public void publish(UiSnapshot snapshot) {
        if (snapshot == null || closed) {
            return;
        }
        synchronized (stateLock) {
            if (closed) {
                return;
            }
            if (!clients.isEmpty()) {
                Snapshot snapshotMessage = encode(snapshot);
                for (Client client : clients) {
                    client.offerSnapshot(snapshotMessage);
                }
            }
            if (sendEvents && ring != null) {
                long newest = lastEventN;
                List<UiEvent> events = ring.recent(UiEventRing.CAPACITY, false, 0);
                for (UiEvent event : events) {
                    if (event.n <= lastEventN) {
                        continue;
                    }
                    byte[] frame = UiWire.event(event);
                    if (!clients.isEmpty()) {
                        for (Client client : clients) {
                            if (event.n > client.lastEventN) {
                                client.offerEvent(frame);
                                client.lastEventN = event.n;
                            }
                        }
                    }
                    newest = Math.max(newest, event.n);
                }
                lastEventN = newest;
            }
        }
    }

    /** Stops listening and disconnects every subscriber. */
    @Override
    public void close() {
        synchronized (ACTIVE) {
            if (active == this) {
                active = null;
            }
        }
        shutdown();
    }

    private void shutdown() {
        if (closed) {
            return;
        }
        closed = true;
        try {
            server.close();
        } catch (IOException ignored) {
            // closing what is already gone
        }
        List<Client> ending;
        synchronized (stateLock) {
            ending = new ArrayList<>(clients);
            clients.clear();
        }
        for (Client client : ending) {
            client.close();
        }
        LOG.info("ui stream stopped");
    }

    private void accept() {
        while (!closed && server.isOpen()) {
            try {
                SocketChannel channel = server.accept();
                if (channel == null) {
                    continue;
                }
                try {
                    channel.configureBlocking(false);
                    channel.setOption(StandardSocketOptions.TCP_NODELAY, true);
                    channel.setOption(StandardSocketOptions.SO_SNDBUF, 1 << 16);
                } catch (IOException ignored) {
                    // Defaults are fine when the socket refuses them.
                }
                attach(channel);
            } catch (IOException closed) {
                return;
            } catch (RuntimeException failed) {
                LOG.log(Level.WARNING, "ui stream accept failed", failed);
            }
        }
    }

    private void attach(SocketChannel channel) throws IOException {
        Client client = new Client(channel);
        synchronized (stateLock) {
            if (closed) {
                client.close();
                return;
            }
            UiSnapshot current = feed.get();
            if (current != null) {
                client.offerSnapshot(encode(current));
            }
            if (sendEvents && history > 0 && ring != null) {
                // Replay at most the requested number of the ring's records. The
                // current snapshot still goes first; this is the history behind it.
                List<UiEvent> replay = ring.recent(history, false, 0);
                for (UiEvent event : replay) {
                    client.offerEvent(UiWire.event(event));
                }
                client.lastEventN = newestEventN();
            } else {
                // No history was asked for: an event already in the ring is not
                // replayed, even if the next publish has not flushed it yet.
                client.lastEventN = newestEventN();
            }
            clients.add(client);
            client.start();
        }
        LOG.info("ui stream: a client attached (bind 127.0.0.1:" + port + ")");
    }

    private long newestEventN() {
        if (ring == null) {
            return 0;
        }
        UiEvent newest = ring.newest();
        return newest == null ? 0 : newest.n;
    }

    private Snapshot encode(UiSnapshot snapshot) {
        byte[][] frames = new byte[formats.size()][];
        for (int i = 0; i < formats.size(); i++) {
            frames[i] = UiWire.snapshot(snapshot, formats.get(i));
        }
        return new Snapshot(snapshot.revision, frames);
    }

    /** One revision's already-encoded bytes, shared by every subscriber. */
    private static final class Snapshot {
        final long revision;
        final byte[][] frames;

        Snapshot(long revision, byte[][] frames) {
            this.revision = revision;
            this.frames = frames;
        }
    }

    /** One subscriber: a one-deep snapshot mailbox, an event queue, a writer thread. */
    private final class Client extends Thread {
        private final SocketChannel channel;
        private final Object queueLock = new Object();
        private final ArrayDeque<byte[]> events = new ArrayDeque<>();
        private Snapshot pending;
        private volatile boolean alive = true;
        private long lastEventN;
        private long clientDropped;

        Client(SocketChannel channel) {
            super("screen-stream-ui-client");
            this.channel = channel;
            setDaemon(true);
        }

        /** Newest wins: replace the pending revision rather than queueing it. */
        void offerSnapshot(Snapshot snapshot) {
            synchronized (queueLock) {
                if (!alive) {
                    return;
                }
                if (pending != null && pending.revision != snapshot.revision) {
                    drop();
                }
                pending = snapshot;
                queueLock.notifyAll();
            }
        }

        void offerEvent(byte[] frame) {
            synchronized (queueLock) {
                if (!alive) {
                    return;
                }
                if (events.size() >= EVENT_QUEUE) {
                    events.removeFirst();
                    drop();
                }
                events.addLast(frame);
                queueLock.notifyAll();
            }
        }

        private void drop() {
            clientDropped++;
            dropped.incrementAndGet();
        }

        @Override
        public void run() {
            try {
                while (alive) {
                    Snapshot snapshot = null;
                    byte[] event = null;
                    synchronized (queueLock) {
                        while (alive && pending == null && events.isEmpty()) {
                            queueLock.wait(200);
                        }
                        if (!alive) {
                            break;
                        }
                        if (pending != null) {
                            snapshot = pending;
                            pending = null;
                        } else {
                            event = events.removeFirst();
                        }
                    }
                    if (snapshot != null) {
                        for (byte[] frame : snapshot.frames) {
                            if (!write(frame)) {
                                return;
                            }
                        }
                    } else if (event != null && !write(event)) {
                        return;
                    }
                }
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            } finally {
                close();
            }
        }

        /** Writes it all, or gives up after two seconds with no progress. */
        private boolean write(byte[] frame) {
            ByteBuffer buffer = ByteBuffer.wrap(frame);
            long lastProgress = System.nanoTime();
            while (buffer.hasRemaining() && alive) {
                try {
                    int written = channel.write(buffer);
                    if (written > 0) {
                        lastProgress = System.nanoTime();
                        continue;
                    }
                } catch (IOException gone) {
                    LOG.info("ui stream: a client left (" + gone.getMessage()
                            + ", dropped=" + clientDropped + ")");
                    return false;
                }
                if (System.nanoTime() - lastProgress
                        >= WRITE_DEADLINE_MS * 1_000_000L) {
                    LOG.warning("ui stream: disconnecting a client that stopped reading after "
                            + WRITE_DEADLINE_MS + " ms (dropped=" + clientDropped + ")");
                    return false;
                }
                try {
                    Thread.sleep(2);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    return false;
                }
            }
            return buffer.hasRemaining() == false;
        }

        void close() {
            alive = false;
            synchronized (queueLock) {
                pending = null;
                events.clear();
                queueLock.notifyAll();
            }
            try {
                channel.close();
            } catch (IOException ignored) {
                // closing what is already gone
            }
            synchronized (stateLock) {
                clients.remove(this);
            }
        }
    }
}
